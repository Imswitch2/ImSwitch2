"""Panel that shows the metadata of a measurement file or result.

Two tabs. *All metadata* renders whatever
:mod:`imswitch.improcess.model.metadata_tree` found — it never assumes a
particular file layout, so a recording written by a future storer (or by
another program entirely) displays without changes there. *Summary* renders
what :mod:`imswitch.improcess.model.metadata_summary` makes of a layout it
recognises (an ImSwitch recording, an ImProcess result): a title line and cards.
A source no reader recognises gets the raw tree only, as before.
"""

from __future__ import annotations

import json
import re

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.view.icons import improcessIcon
from imswitch.improcess.view.compact_buttons import iconButton
from imswitch.improcess.model.metadata_tree import (
    DEFAULT_LIMITS,
    KIND_ARRAY,
    KIND_ATTRIBUTE,
    KIND_ERROR,
    KIND_GROUP,
    KIND_INFO,
    KIND_ROOT,
    MetadataNode,
    metadata_tree_rows,
    metadata_tree_to_dict,
)
from imswitch.improcess.model.metadata_summary import (
    MetadataSummary,
    SummaryCard,
    SummaryCell,
    summarise,
    summary_to_dict,
    summary_to_text,
)


_NODE_ROLE = QtCore.Qt.UserRole + 1
_MATCH_ROLE = QtCore.Qt.UserRole + 2

#: Full values are also offered as tooltips, but an unbounded tooltip (an
#: embedded OME-XML document, say) is unusable — cap what we put in one.
_TOOLTIP_MAX_CHARS = 2000


class MetadataWidget(QtWidgets.QWidget):
    """Hierarchical, read-only view of a measurement file's metadata."""

    #: Emitted when the user asks to read metadata from a file they pick.
    sigOpenFileRequested = QtCore.Signal()
    #: Emitted when the user asks to re-read the current source.
    sigReloadRequested = QtCore.Signal()
    #: ``(columns, records)`` for the shared Results dock (same contract as
    #: the Profile and ROI stats panels).
    sigResultPushed = QtCore.Signal(object, object)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self._tree: MetadataNode | None = None
        self._filter = ""

        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(4, 4, 4, 4)
        self.setLayout(layout)

        self._sourceText = ""
        self.sourceLabel = QtWidgets.QLabel("No file loaded")
        self.sourceLabel.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        # A measurement path is long; keep it on one line (elided, full text in
        # the tooltip) so the header never eats three rows of the panel.
        self.sourceLabel.setWordWrap(False)
        self.sourceLabel.setSizePolicy(
            QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred
        )
        self.openButton = iconButton(
            instrumentIcon('open-folder'),
            "Open file...",
            "Open file...: read metadata from any supported file, without loading its data",
        )
        self.openButton.clicked.connect(self.sigOpenFileRequested)
        self.reloadButton = iconButton(
            instrumentIcon('refresh'), "Reload", "Reload: re-read the metadata of the current file"
        )
        self.reloadButton.setEnabled(False)
        self.reloadButton.clicked.connect(self.sigReloadRequested)

        sourceRow = QtWidgets.QHBoxLayout()
        sourceRow.setContentsMargins(0, 0, 0, 0)
        sourceRow.addWidget(self.sourceLabel, 1)
        sourceRow.addWidget(self.openButton)
        sourceRow.addWidget(self.reloadButton)
        layout.addLayout(sourceRow)

        self.filterEdit = QtWidgets.QLineEdit()
        self.filterEdit.setPlaceholderText("Filter by name or value...")
        self.filterEdit.setClearButtonEnabled(True)
        self.filterEdit.textChanged.connect(self.applyFilter)
        layout.addWidget(self.filterEdit)

        self.tree = QtWidgets.QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Name", "Value", "Type"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.tree.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.tree.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._onContextMenu)
        header = self.tree.header()
        # Value takes the slack so Name and Type are always both on screen;
        # values too long for the column are elided, with the full text in the
        # tooltip and in "Copy value".
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        header.setStretchLastSection(False)
        self.summaryView = MetadataSummaryView()
        self.summaryView.sigShowInAllMetadata.connect(self.showInAllMetadata)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.summaryView, "Summary")
        self.tabs.addTab(self.tree, "All metadata")
        self.tabs.currentChanged.connect(self._onTabChanged)
        self.tabs.tabBar().setVisible(False)
        self.tabs.setCurrentWidget(self.tree)
        # Set when the user picks a tab, so following the current item does
        # not keep throwing them back to the Summary.
        self._preferredTab = None
        self._summary: MetadataSummary | None = None
        layout.addWidget(self.tabs, 1)

        self.expandButton = iconButton(
            instrumentIcon('expand'), "Expand all", "Expand all entries of the tree"
        )
        self.expandButton.clicked.connect(self.tree.expandAll)
        self.collapseButton = iconButton(
            instrumentIcon('collapse'), "Collapse all", "Collapse the tree to its top level"
        )
        self.collapseButton.clicked.connect(self._collapseToTop)
        self.copyButton = iconButton(
            instrumentIcon('duplicate'), "Copy", "Copy the selected rows as tab-separated text"
        )
        self.copyButton.clicked.connect(self._onCopy)
        self.exportButton = iconButton(
            instrumentIcon('export'),
            "Export...",
            "Export...: save the whole metadata tree as JSON (with the summary, when there is one) or CSV, "
            "or the summary as text",
        )
        self.exportButton.clicked.connect(self._onExport)
        self.pushButton = iconButton(
            improcessIcon("append-table"),
            "To Results",
            "To Results: send the visible metadata entries to the Results table",
        )
        self.pushButton.clicked.connect(self.pushToResults)

        buttonRow = QtWidgets.QHBoxLayout()
        buttonRow.setContentsMargins(0, 0, 0, 0)
        for button in (
            self.expandButton,
            self.collapseButton,
            self.copyButton,
            self.exportButton,
            self.pushButton,
        ):
            buttonRow.addWidget(button)
        buttonRow.addStretch(1)
        layout.addLayout(buttonRow)

        self.statusLabel = QtWidgets.QLabel("")
        self.statusLabel.setWordWrap(True)
        layout.addWidget(self.statusLabel)

        self._setActionsEnabled(False)

    # -- public API ----------------------------------------------------------

    def setMetadataTree(
        self,
        node: MetadataNode | None,
        sourceLabel: str | None = None,
        *,
        provenanceDocument=None,
        dataset: str | None = None,
    ) -> None:
        """Render ``node`` (or clear the panel when it is None).

        ``provenanceDocument`` is a result's provenance read from beside the
        file (a CSV's companion JSON); ``dataset`` the data item being shown,
        so a multi-detector file's summary opens on it.
        """
        self._tree = node
        self.tree.clear()
        if sourceLabel is not None:
            self.setSourceLabel(sourceLabel)
        self._setSummary(
            summarise(node, document=provenanceDocument, dataset=dataset) if node is not None else None
        )
        if node is None:
            self._setActionsEnabled(False)
            self.setStatus("")
            return

        rootItem = self._makeItem(node)
        self.tree.addTopLevelItem(rootItem)
        rootItem.setExpanded(True)
        for child in range(rootItem.childCount()):
            rootItem.child(child).setExpanded(True)
        self._setActionsEnabled(True)
        self.setStatus(f"{node.count()} entries")
        self.applyFilter(self._filter)
        self._onTabChanged(self.tabs.currentIndex(), byUser=False)

    def currentTree(self) -> MetadataNode | None:
        return self._tree

    def currentSummary(self) -> MetadataSummary | None:
        """The summary on the Summary tab; None for a source not recognised."""
        return self._summary

    def summaryText(self) -> str:
        """The summary (the recording on show) as aligned plain text."""
        if self._summary is None:
            return ""
        return summary_to_text(self._summary, self.summaryView.currentSection())

    def showSummaryTab(self) -> None:
        if self._summary is not None:
            self.tabs.setCurrentWidget(self.summaryView)

    def showInAllMetadata(self, path: str) -> bool:
        """Switch to the raw tree and select the node at ``path`` (or its
        nearest ancestor present in the tree). True when one was found."""
        item = self._findItem(path)
        if item is None:
            return False
        if item.isHidden() or any(parent.isHidden() for parent in _ancestors(item)):
            self.filterEdit.setText("")
        for parent in _ancestors(item):
            parent.setExpanded(True)
        self._settingTab = True
        try:
            self.tabs.setCurrentWidget(self.tree)
        finally:
            self._settingTab = False
        self._onTabChanged(self.tabs.currentIndex(), byUser=False)
        self.tree.clearSelection()
        self.tree.setCurrentItem(item)
        item.setSelected(True)
        self.tree.scrollToItem(item, QtWidgets.QAbstractItemView.PositionAtCenter)
        return True

    def _findItem(self, path: str):
        root = self.tree.topLevelItem(0)
        if root is None or not path:
            return None
        byPath = {}
        stack = [root]
        while stack:
            item = stack.pop()
            node = item.data(0, _NODE_ROLE)
            if node is not None:
                byPath.setdefault(node.path, item)
            stack.extend(item.child(index) for index in range(item.childCount()))
        candidate = str(path)
        while candidate:
            if candidate in byPath:
                return byPath[candidate]
            if "/" not in candidate.strip("/"):
                break
            candidate = candidate.rstrip("/").rsplit("/", 1)[0]
        return None

    def _setSummary(self, summary: MetadataSummary | None) -> None:
        self._summary = summary
        self.summaryView.setSummary(summary)
        self.summaryView.applyFilter(self._filter)
        bar = self.tabs.tabBar()
        bar.setVisible(summary is not None)
        self._settingTab = True
        try:
            if summary is None:
                self.tabs.setCurrentWidget(self.tree)
            elif self._preferredTab is not None:
                self.tabs.setCurrentIndex(self._preferredTab)
            else:
                self.tabs.setCurrentWidget(self.summaryView)
        finally:
            self._settingTab = False
        self._onTabChanged(self.tabs.currentIndex(), byUser=False)

    def _onTabChanged(self, index: int, byUser: bool = True) -> None:
        if not hasattr(self, "copyButton"):
            return      # still being built
        onSummary = self.tabs.currentWidget() is self.summaryView
        if byUser and self._summary is not None and not getattr(self, "_settingTab", False):
            self._preferredTab = index
        self.copyButton.setText("Copy summary" if onSummary else "Copy")
        self.copyButton.setAccessibleName(self.copyButton.text())
        self.copyButton.setToolTip(
            "Copy the summary as plain text" if onSummary else "Copy the selected rows as tab-separated text"
        )
        hasTree = self._tree is not None
        self.expandButton.setEnabled(hasTree and not onSummary)
        self.collapseButton.setEnabled(hasTree and not onSummary)
        self._updateStatus()

    def setSourceLabel(self, text: str) -> None:
        self._sourceText = str(text or "")
        self.sourceLabel.setToolTip(self._sourceText)
        self._updateSourceLabelText()

    def sourceLabelText(self) -> str:
        """The full (un-elided) source text currently shown in the header."""
        return self._sourceText

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._updateSourceLabelText()

    def _updateSourceLabelText(self) -> None:
        text = self._sourceText or "No file loaded"
        metrics = QtGui.QFontMetrics(self.sourceLabel.font())
        width = max(self.sourceLabel.width(), 80)
        self.sourceLabel.setText(
            metrics.elidedText(text, QtCore.Qt.ElideMiddle, width)
        )

    def setStatus(self, text: str) -> None:
        self.statusLabel.setText(text or "")

    def setReloadEnabled(self, enabled: bool) -> None:
        self.reloadButton.setEnabled(bool(enabled))

    def applyFilter(self, query: str) -> None:
        """Hide rows that neither match ``query`` nor contain a match.

        Ancestors of a match stay visible (and get expanded) so a hit deep in
        the hierarchy is still readable in context.
        """
        self._filter = str(query or "")
        needle = self._filter.strip().lower()
        self._summaryMatches = self.summaryView.applyFilter(needle)
        root = self.tree.topLevelItem(0)
        if root is None:
            return
        self._treeMatches = self._applyFilterToItem(root, needle)
        self._updateStatus()

    def _updateStatus(self) -> None:
        needle = self._filter.strip()
        if self._tree is None:
            return
        if self.tabs.currentWidget() is self.summaryView and self._summary is not None:
            matched, total = getattr(self, "_summaryMatches", (0, 0))
            self.setStatus(f"{matched} of {total} summary values match" if needle
                           else f"Summary of {total} values · {self._tree.count()} entries in All metadata")
        elif not needle:
            self.setStatus(f"{self._tree.count()} entries")
        else:
            self.setStatus(f"{getattr(self, '_treeMatches', 0)} of {self._tree.count()} entries match")

    def visibleRows(self) -> list[dict[str, str]]:
        """``path``/``value``/``type`` rows for everything the filter leaves visible."""
        rows: list[dict[str, str]] = []
        root = self.tree.topLevelItem(0)
        if root is None:
            return rows
        stack = [root]
        while stack:
            item = stack.pop()
            for index in range(item.childCount()):
                stack.append(item.child(index))
            if item.isHidden():
                continue
            node = item.data(0, _NODE_ROLE)
            if node is None or node.kind in (KIND_ROOT, KIND_GROUP):
                continue
            rows.append(
                {
                    "path": node.path,
                    "value": node.display_value(DEFAULT_LIMITS),
                    "type": node.detail,
                }
            )
        rows.sort(key=lambda row: row["path"])
        return rows

    def copySummaryToClipboard(self) -> None:
        text = self.summaryText()
        clipboard = QtWidgets.QApplication.clipboard()
        if text and clipboard is not None:
            clipboard.setText(text)
            self.setStatus("Copied the summary")

    def _onCopy(self) -> None:
        if self.tabs.currentWidget() is self.summaryView and self._summary is not None:
            self.copySummaryToClipboard()
        else:
            self.copySelectionToClipboard()

    def copySelectionToClipboard(self) -> None:
        items = self.tree.selectedItems()
        if not items:
            root = self.tree.topLevelItem(0)
            items = [root] if root is not None else []
        lines = [
            "\t".join(item.text(column) for column in range(3))
            for item in items
        ]
        if not lines:
            return
        clipboard = QtWidgets.QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText("\n".join(lines))
        self.setStatus(f"Copied {len(lines)} row(s)")

    def pushToResults(self) -> None:
        """Send the currently visible entries to the shared Results table."""
        rows = self.visibleRows()
        if not rows:
            return
        self.sigResultPushed.emit(["path", "value", "type"], rows)

    def toJson(self) -> str:
        if self._tree is None:
            return "{}"
        payload = metadata_tree_to_dict(self._tree)
        if self._summary is not None:
            # An extra key beside the tree's own: readers of the tree format
            # see what they always saw.
            payload["summary"] = summary_to_dict(self._summary)
        return json.dumps(payload, indent=2, default=str)

    def toCsv(self) -> str:
        from imswitch.improcess.view.ResultsTableWidget import records_to_csv

        if self._tree is None:
            return ""
        return records_to_csv(["path", "value", "type"], metadata_tree_rows(self._tree))

    # -- internals -----------------------------------------------------------

    def _setActionsEnabled(self, enabled: bool) -> None:
        for button in (
            self.expandButton,
            self.collapseButton,
            self.copyButton,
            self.exportButton,
            self.pushButton,
        ):
            button.setEnabled(bool(enabled))

    def _makeItem(self, node: MetadataNode) -> QtWidgets.QTreeWidgetItem:
        value = node.display_value(DEFAULT_LIMITS)
        item = QtWidgets.QTreeWidgetItem([node.name, value, node.detail])
        item.setData(0, _NODE_ROLE, node)
        item.setToolTip(0, node.path or node.name)
        if value:
            item.setToolTip(1, value[:_TOOLTIP_MAX_CHARS])
        if node.kind in (KIND_ROOT, KIND_GROUP, KIND_ARRAY):
            font = item.font(0)
            font.setBold(True)
            item.setFont(0, font)
        if node.kind == KIND_ERROR:
            item.setForeground(0, QtGui.QBrush(QtGui.QColor("#c0392b")))
            item.setForeground(1, QtGui.QBrush(QtGui.QColor("#c0392b")))
        elif node.kind == KIND_INFO:
            item.setForeground(0, QtGui.QBrush(QtGui.QColor("#888888")))
        for child in node.children:
            item.addChild(self._makeItem(child))
        return item

    def _applyFilterToItem(self, item: QtWidgets.QTreeWidgetItem, needle: str) -> int:
        """Hide/show ``item`` and its subtree; return the number of matches."""
        childMatches = 0
        for index in range(item.childCount()):
            childMatches += self._applyFilterToItem(item.child(index), needle)

        selfMatches = bool(needle) and self._itemMatches(item, needle)
        if not needle:
            item.setHidden(False)
            item.setData(0, _MATCH_ROLE, False)
            return 0

        visible = selfMatches or childMatches > 0
        item.setHidden(not visible)
        item.setData(0, _MATCH_ROLE, selfMatches)
        if childMatches:
            item.setExpanded(True)
        return childMatches + (1 if selfMatches else 0)

    @staticmethod
    def _itemMatches(item: QtWidgets.QTreeWidgetItem, needle: str) -> bool:
        return any(needle in item.text(column).lower() for column in range(3))

    def _collapseToTop(self) -> None:
        self.tree.collapseAll()
        root = self.tree.topLevelItem(0)
        if root is not None:
            root.setExpanded(True)

    def _onContextMenu(self, position) -> None:
        item = self.tree.itemAt(position)
        if item is None:
            return
        node = item.data(0, _NODE_ROLE)
        menu = QtWidgets.QMenu(self)
        copyRow = menu.addAction("Copy row")
        copyValue = menu.addAction("Copy value")
        copyPath = menu.addAction("Copy path")
        copySubtree = menu.addAction("Copy subtree as JSON")
        chosen = menu.exec_(self.tree.viewport().mapToGlobal(position))
        if chosen is None:
            return
        if chosen is copyRow:
            self.copySelectionToClipboard()
            return
        if chosen is copyValue:
            text = item.text(1)
        elif chosen is copyPath:
            text = node.path if node is not None else item.text(0)
        else:
            text = (
                json.dumps(metadata_tree_to_dict(node), indent=2, default=str)
                if node is not None
                else ""
            )
        clipboard = QtWidgets.QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)

    def _onExport(self) -> None:
        if self._tree is None:
            return
        path, selected = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export metadata",
            f"{self._tree.name}_metadata.json",
            "JSON (*.json);;CSV (*.csv)" + (";;Summary as text (*.txt)" if self._summary is not None else ""),
        )
        if not path:
            return
        as_csv = path.lower().endswith(".csv") or "csv" in (selected or "").lower()
        as_text = self._summary is not None and (path.lower().endswith(".txt") or "txt" in (selected or "").lower())
        try:
            with open(path, "w", encoding="utf-8") as file:
                file.write(self.summaryText() if as_text else (self.toCsv() if as_csv else self.toJson()))
        except OSError as exc:
            self.setStatus(f"Could not export metadata: {exc}")
            return
        self.setStatus(f"Exported metadata to {path}")


def _ancestors(item: QtWidgets.QTreeWidgetItem):
    parent = item.parent()
    while parent is not None:
        yield parent
        parent = parent.parent()


# --- Summary tab ---------------------------------------------------------------

#: Status colours, from the Log panel's levels so they read the same; a
#: darker variant of each for a light theme. Always paired with a symbol or a
#: word, never colour alone.
_STATUS_COLOURS = {
    "ok": ("#2ec27e", "#1a7f4b"),       # calm green: complete, verified
    "warn": ("#e5a50a", "#9c6a00"),     # amber: stopped early, assumed, not verified
    "error": ("#f66151", "#c0392b"),    # only for a card that failed
}

#: Semantic icon id (metadata_summary) -> the panel's icon set: qtawesome's
#: Material Design icons, as every other ImProcess icon, tinted per theme.
_ICON_NAMES = {
    "acquisition": "mdi6.clock-outline",
    "image": "mdi6.image-outline",
    "scan": "mdi6.dots-grid",
    "lasers": "mdi6.laser-pointer",
    "processing": "mdi6.cog-transfer-outline",
    "detectors": "mdi6.camera-iris",
    "stage": "mdi6.axis-arrow",
    "recording": "mdi6.harddisk",
    "other": "mdi6.dots-horizontal",
    "original": "mdi6.file-document-outline",
    "ok": "mdi6.check-circle-outline",
    "warn": "mdi6.alert-outline",
    "error": "mdi6.alert-circle-outline",
}

_NUMBER_UNIT = re.compile(r"^([−\-+]?\d[\d,]*(?:\.\d+)?(?:e[−\-+]?\d+)?)(?:\s?(%|[^\d\s()×,·.]{1,3}))?$")
_ELIDE_AT = 160


def summaryIcon(icon_id: str, color: str, owner=None) -> QtGui.QIcon:
    """The panel's icon for ``icon_id`` in ``color``; an empty icon when the
    icon set is unavailable (the text still says it)."""
    name = _ICON_NAMES.get(icon_id)
    if not name:
        return QtGui.QIcon()
    try:
        from imswitch.improcess.view.icons import namedIcon

        return namedIcon(name, color=color, owner=owner)
    except Exception:
        try:
            import qtawesome as qta

            return qta.icon(name, color=color)
        except Exception:
            return QtGui.QIcon()


def wavelengthColour(nm: float | None) -> QtGui.QColor | None:
    """The visible colour of ``nm``; None outside 380–780 nm (no colour to show)."""
    if nm is None or not (380.0 <= nm <= 780.0):
        return None
    try:
        from imswitch.imcommon.view.guitools.colorutils import wavelengthToHex

        value = wavelengthToHex(nm)
        if isinstance(value, str):
            colour = QtGui.QColor(value)
            if colour.isValid():
                return colour
    except Exception:
        pass
    return None


class _Theme:
    """Colours derived from the widget's palette, which the application style
    sheet sets: the panel follows whatever theme ImSwitch runs with."""

    def __init__(self, widget: QtWidgets.QWidget):
        widget.ensurePolished()
        palette = widget.palette()
        self.text = palette.color(QtGui.QPalette.WindowText)
        self.window = palette.color(QtGui.QPalette.Window)
        self.dark = self.window.lightnessF() < 0.5
        self.muted = _mix(self.text, self.window, 0.40)
        self.faint = _mix(self.text, self.window, 0.78)
        self.hover = _mix(self.text, self.window, 0.90)
        self.card = _mix(self.text, self.window, 0.955)

    def status(self, status: str) -> QtGui.QColor:
        if status in _STATUS_COLOURS:
            return QtGui.QColor(_STATUS_COLOURS[status][0 if self.dark else 1])
        return self.muted


def _mix(a: QtGui.QColor, b: QtGui.QColor, t: float) -> QtGui.QColor:
    """``a`` moved ``t`` of the way to ``b``."""
    return QtGui.QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
    )


def _cellStatus(cell: SummaryCell) -> str:
    return "missing" if cell.missing else cell.status


def _scaledFont(font: QtGui.QFont, factor: float) -> QtGui.QFont:
    font = QtGui.QFont(font)
    if font.pixelSize() > 0:
        font.setPixelSize(max(7, round(font.pixelSize() * factor)))
    elif font.pointSizeF() > 0:
        font.setPointSizeF(max(6.0, font.pointSizeF() * factor))
    return font


def _pixelSize(font: QtGui.QFont) -> float:
    if font.pixelSize() > 0:
        return float(font.pixelSize())
    return font.pointSizeF() * 96.0 / 72.0 if font.pointSizeF() > 0 else 12.0


def _emphasise(label: QtWidgets.QLabel, factor: float) -> int:
    """Make ``label`` a heading: bold, ``factor`` times the text size. Done
    with a style sheet, which the application's own (a font size on every
    widget) would otherwise override. Returns the heading's pixel size."""
    label.ensurePolished()
    size = max(8, round(_pixelSize(label.font()) * factor))
    label.setStyleSheet(f"font-size: {size}px; font-weight: bold;")
    return size


def _cellTooltip(cell: SummaryCell) -> str:
    full = cell.full_text if len(cell.full_text) <= 2000 else cell.full_text[:2000] + "…"
    return full + (f"\n\n{cell.tooltip}" if cell.tooltip else "")


class _Plan:
    """Where everything of a :class:`_SummaryTable` goes at one width."""

    def __init__(self):
        self.height = 0
        self.header: list[tuple[QtCore.QRect, str, bool]] = []
        self.headerRule = -1
        self.rows: list[tuple[int, QtCore.QRect]] = []         # (row index, band)
        self.cells: list[tuple[QtCore.QRect, SummaryCell, dict]] = []


class _SummaryTable(QtWidgets.QWidget):
    """A table painted to fit its card, never wider and never scrolling.

    Columns are as wide as their content. When the card is narrower than
    that, the columns that do not fit are folded under each row as
    ``Header value`` pairs (a form's long values wrap instead); text is
    elided only when a single value is wider than the whole card, the full
    value then in the tooltip. Numbers are right-aligned down their column
    with the unit in a lighter tone; a qualifier (``follows Live``,
    ``assumed``) follows the number, smaller."""

    _GAP = 14            # between columns
    _FOLD_INDENT = 14    # folded pairs under a row

    def __init__(self, columns, rows, theme: _Theme, view: "MetadataSummaryView", *, header: bool = True,
                 labelColumn: bool = False):
        super().__init__()
        self._view = view
        self._theme = theme
        self._columns = [str(column) for column in columns]
        self._rows = [list(row) for row in rows]
        self._header = header
        self._labelColumn = labelColumn
        self._hidden: set[int] = set()
        self._plans: dict[int, _Plan] = {}
        self._hoverRow = -1
        self.setMouseTracking(True)
        self.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
        self.setContextMenuPolicy(QtCore.Qt.DefaultContextMenu)
        self.ensurePolished()
        self._fonts()
        self._numeric = self._numericColumns(self._rows)
        self._icons: dict[str, QtGui.QPixmap] = {}
        for status in ("ok", "warn"):
            self._icons[status] = summaryIcon(status, theme.status(status).name(), self).pixmap(self._iconSize, self._iconSize)
        self.setFixedHeight(self._plan(max(self.sizeHint().width(), 200)).height)

    # -- data ----------------------------------------------------------------
    def rowCount(self) -> int:
        return len(self._rows)

    def visibleRowCount(self) -> int:
        return len(self._rows) - len(self._hidden)

    def isRowHidden(self, row: int) -> bool:
        return row in self._hidden

    def columnTitles(self) -> list[str]:
        return list(self._columns)

    def rowCells(self, row: int) -> list[SummaryCell]:
        return list(self._rows[row])

    def foldedColumns(self) -> list[int]:
        """Columns folded under their rows at the current width."""
        plan = self._plan(self.width())
        shown = {info["column"] for _rect, _cell, info in plan.cells if not info.get("folded")}
        return [c for c in range(len(self._columns)) if c not in shown] if self._rows else []

    def elidedCells(self) -> list[SummaryCell]:
        return [cell for _rect, cell, info in self._plan(self.width()).cells if info.get("elided")]

    def paintedRows(self) -> list[int]:
        return [row for row, _band in self._plan(self.width()).rows]

    def cellAt(self, pos) -> SummaryCell | None:
        point = QtCore.QPoint(int(pos.x()), int(pos.y()))
        plan = self._plan(self.width())
        for rect, cell, info in plan.cells:
            if rect.contains(point):
                if self._labelColumn and info["column"] == 0:
                    return self._rows[info["row"]][-1]
                return cell
        for row, band in plan.rows:
            if band.contains(point) and self._labelColumn:
                return self._rows[row][-1]
        return None

    @staticmethod
    def _numericColumns(rows) -> set:
        columns = set()
        width = max((len(row) for row in rows), default=0)
        for c in range(1, width):      # the first column names the row
            texts = [row[c].text for row in rows if c < len(row) and not row[c].missing and row[c].text not in ("—", "")]
            if texts and all(_NUMBER_UNIT.match(text) for text in texts):
                columns.add(c)
        return columns

    def filterRows(self, needle: str, titleMatches: bool) -> tuple[int, int]:
        """Hide rows without ``needle`` (in a value, a label or a raw key);
        ``(visible, total)`` rows."""
        self._hidden = set()
        for r, row in enumerate(self._rows):
            if not needle or titleMatches:
                continue
            texts = []
            for cell in row:
                texts.append(cell.full_text.lower())
                texts.extend(key.lower() for key in cell.keys)
            if not any(needle in text for text in texts):
                self._hidden.add(r)
        self._plans.clear()
        self._updateHeight()
        self.update()
        return len(self._rows) - len(self._hidden), len(self._rows)

    # -- measuring -----------------------------------------------------------
    def _fonts(self):
        self._font = QtGui.QFont(self.font())
        self._small = _scaledFont(self._font, 0.88)
        self._italic = QtGui.QFont(self._font)
        self._italic.setItalic(True)
        self._fm = QtGui.QFontMetrics(self._font)
        self._sfm = QtGui.QFontMetrics(self._small)
        self._ifm = QtGui.QFontMetrics(self._italic)
        self._lineHeight = self._fm.height() + 5
        self._iconSize = max(12, self._fm.height() - 1)

    def _split(self, cell: SummaryCell, column: int):
        """``(number, unit)`` of a numeric cell, else None."""
        if column not in self._numeric or cell.missing:
            return None
        match = _NUMBER_UNIT.match(cell.text)
        return (match.group(1), match.group(2) or "") if match else None

    def _lead(self, cell: SummaryCell) -> int:
        """Room for a swatch or a status symbol before the text."""
        if wavelengthColour(cell.wavelength_nm) is not None:
            return self._iconSize + 5
        if not cell.missing and cell.status in self._icons and not self._icons[cell.status].isNull():
            return self._iconSize + 4
        return 0

    def _text(self, cell: SummaryCell) -> str:
        return cell.text if len(cell.text) <= _ELIDE_AT else cell.text[: _ELIDE_AT - 1] + "…"

    @staticmethod
    def _advance(metrics: QtGui.QFontMetrics, text: str) -> int:
        """Room ``text`` needs: a little more than its advance, which is what
        ``elidedText`` wants before it leaves a text whole."""
        return max(metrics.horizontalAdvance(text), metrics.boundingRect(text).width()) + 3

    def _numberWidth(self, parts) -> int:
        number, unit = parts
        return self._advance(self._fm, number + ((" " if unit != "%" else "") + unit if unit else ""))

    def _secondaryWidth(self, cell: SummaryCell) -> int:
        return (6 + self._advance(self._sfm, cell.secondary)) if cell.secondary and not cell.missing else 0

    def _cellWidth(self, cell: SummaryCell, column: int) -> int:
        if cell.missing:
            return self._advance(self._ifm, cell.text)
        parts = self._split(cell, column)
        main = self._numberWidth(parts) if parts else self._advance(self._fm, self._text(cell))
        return self._lead(cell) + main + self._secondaryWidth(cell)

    def _wrappedLines(self, cell: SummaryCell, width: int) -> int:
        """Lines ``cell`` takes word-wrapped in ``width`` (its qualifier on a
        line of its own when it does not fit beside)."""
        if cell.missing or self._cellWidth(cell, -1) <= width:
            return 1
        room = max(width - self._lead(cell), 20)
        bound = self._fm.boundingRect(QtCore.QRect(0, 0, room, 100000), int(QtCore.Qt.TextWordWrap),
                                      self._text(cell))
        lines = max(1, round(bound.height() / max(self._fm.lineSpacing(), 1)))
        return lines + (1 if cell.secondary else 0)

    def _heightOf(self, lines: int) -> int:
        return (lines - 1) * self._fm.lineSpacing() + self._lineHeight

    def _columnMetrics(self):
        """Per column: ``(natural width, number edge)`` -- the edge numbers
        right-align to, before any qualifier."""
        metrics = []
        for c in range(len(self._columns)):
            header = self._advance(self._sfm, self._columns[c]) if self._header else 0
            cells = [row[c] for i, row in enumerate(self._rows) if c < len(row) and i not in self._hidden]
            if c in self._numeric:
                edge = max([self._lead(cell) + self._numberWidth(self._split(cell, c)) for cell in cells
                            if self._split(cell, c)] + [header])
                width = max([edge + self._secondaryWidth(cell) for cell in cells if not cell.missing] + [edge]
                            + [self._cellWidth(cell, c) for cell in cells])
            else:
                edge = 0
                width = max([self._cellWidth(cell, c) for cell in cells] + [header])
            metrics.append((width, edge))
        return metrics

    def sizeHint(self):
        metrics = self._columnMetrics()
        width = sum(w for w, _ in metrics) + self._GAP * max(len(metrics) - 1, 0)
        return QtCore.QSize(width, self._plan(width).height)

    def minimumSizeHint(self):
        return QtCore.QSize(60, self._lineHeight)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._plan(width).height

    # -- the plan ------------------------------------------------------------
    def _plan(self, width: int) -> _Plan:
        width = max(int(width), 60)
        plan = self._plans.get(width)
        if plan is None:
            plan = self._makePlan(width)
            if len(self._plans) > 16:
                self._plans.clear()
            self._plans[width] = plan
        return plan

    def _makePlan(self, width: int) -> _Plan:
        plan = _Plan()
        if not self._rows:
            return plan
        metrics = self._columnMetrics()
        natural = [w for w, _ in metrics]
        lh = self._lineHeight
        y = 0
        if self._labelColumn:
            return self._formPlan(plan, width, natural)
        # How many columns fit side by side; the rest fold under each row.
        used, shown = 0, 0
        for c, w in enumerate(natural):
            need = w + (self._GAP if c else 0)
            if used + need > width and c > 0:
                break
            used += need
            shown += 1
        widths = natural[:shown]
        if widths and widths[0] > width:
            widths[0] = width
        folded = list(range(shown, len(natural)))
        x_positions, x = [], 0
        for w in widths:
            x_positions.append(x)
            x += w + self._GAP
        if self._header:
            for c in range(shown):
                numeric = c in self._numeric
                rect = QtCore.QRect(x_positions[c], 0, metrics[c][1] if numeric else widths[c], lh)
                plan.header.append((rect, self._columns[c], numeric))
            y = lh
            plan.headerRule = y
            y += 2
        for r, row in enumerate(self._rows):
            if r in self._hidden:
                continue
            top = y
            for c in range(min(shown, len(row))):
                rect = QtCore.QRect(x_positions[c], y, widths[c], lh)
                info = {"row": r, "column": c, "edge": metrics[c][1] if c in self._numeric else 0,
                        "elided": self._cellWidth(row[c], c) > widths[c]}
                plan.cells.append((rect, row[c], info))
            y += lh
            if folded:
                y = self._foldPairs(plan, r, row, folded, width, y)
            plan.rows.append((r, QtCore.QRect(0, top, width, y - top)))
        plan.height = y + 1
        return plan

    def _foldPairs(self, plan, r, row, folded, width, y) -> int:
        """The columns that did not fit, as ``Header value`` pairs that flow
        and wrap; a value too long for a line of its own wraps."""
        lh = self._lineHeight
        indent = self._FOLD_INDENT
        x, lineBottom = indent, y + lh
        placed = False
        for c in folded:
            if c >= len(row):
                continue
            cell = row[c]
            label = self._columns[c]
            labelWidth = self._advance(self._sfm, label) + 3
            total = labelWidth + self._cellWidth(cell, -1)
            if placed and x + total > width:
                x, y = indent, lineBottom
                lineBottom = y + lh
            available = width - x
            lines = 1
            if total > available:
                lines = self._wrappedLines(cell, available - labelWidth)
            height = self._heightOf(lines)
            rect = QtCore.QRect(x, y, min(total, available), height)
            plan.cells.append((rect, cell, {"row": r, "column": c, "folded": True, "label": label,
                                            "labelWidth": labelWidth, "wrap": lines > 1, "edge": 0,
                                            "elided": False}))
            lineBottom = max(lineBottom, y + height)
            x += rect.width() + self._GAP
            placed = True
        return lineBottom if placed else y

    def _formPlan(self, plan: _Plan, width: int, natural: list[int]) -> _Plan:
        """Label and value side by side, the label column as wide as its
        longest label; the value wraps in what is left. When the labels need
        more than 58 % of the width, each value goes under its label."""
        lh = self._lineHeight
        stacked = natural[0] > width * 0.58
        labelWidth = width if stacked else natural[0]
        valueX = self._FOLD_INDENT if stacked else labelWidth + self._GAP
        valueWidth = max(width - valueX, 40)
        y = 0
        for r, row in enumerate(self._rows):
            if r in self._hidden:
                continue
            label, value = row[0], row[-1]
            lines = self._wrappedLines(value, valueWidth)
            height = self._heightOf(lines)
            top = y
            plan.cells.append((QtCore.QRect(0, y, labelWidth, lh), label,
                               {"row": r, "column": 0, "elided": self._cellWidth(label, 0) > labelWidth}))
            if stacked:
                y += lh - 3
            plan.cells.append((QtCore.QRect(valueX, y, valueWidth, height), value,
                               {"row": r, "column": 1, "wrap": lines > 1, "edge": 0, "elided": False}))
            y += height
            plan.rows.append((r, QtCore.QRect(0, top, width, y - top)))
        plan.height = y + 1
        return plan

    # -- painting ------------------------------------------------------------
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._updateHeight()

    def _updateHeight(self):
        height = self._plan(self.width()).height
        if height != self.height() or self.minimumHeight() != height:
            self.setFixedHeight(height)

    def paintEvent(self, event):
        plan = self._plan(self.width())
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.TextAntialiasing)
        theme = self._theme
        for row, band in plan.rows:
            if row == self._hoverRow:
                painter.fillRect(band.adjusted(-4, 0, 4, 0), theme.hover)
        painter.setFont(self._small)
        for rect, text, numeric in plan.header:
            painter.setPen(theme.muted)
            align = (QtCore.Qt.AlignRight if numeric else QtCore.Qt.AlignLeft) | QtCore.Qt.AlignVCenter
            painter.drawText(rect, align, self._sfm.elidedText(text, QtCore.Qt.ElideRight, max(rect.width(), 1))
                             if not numeric else text)
        if plan.headerRule >= 0:
            painter.setPen(QtGui.QPen(theme.faint, 1))
            painter.drawLine(0, plan.headerRule, self.width(), plan.headerRule)
        for rect, cell, info in plan.cells:
            if info.get("folded"):
                painter.setFont(self._small)
                painter.setPen(theme.muted)
                labelRect = QtCore.QRect(rect.left(), rect.top(), info["labelWidth"], rect.height())
                painter.drawText(labelRect, QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, info["label"])
                self._paintCell(painter, rect.adjusted(info["labelWidth"], 0, 0, 0), cell, -1, 0, info.get("wrap", False))
            elif self._labelColumn and info["column"] == 0:
                painter.setFont(self._font)
                painter.setPen(theme.muted)
                painter.drawText(rect, QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter,
                                 self._fm.elidedText(cell.text, QtCore.Qt.ElideRight, rect.width()))
            else:
                self._paintCell(painter, rect, cell, info["column"], info.get("edge", 0), info.get("wrap", False))
        painter.end()

    def _paintCell(self, painter, rect, cell, column, edge, wrap):
        theme = self._theme
        lh = self._lineHeight
        line = QtCore.QRect(rect.left(), rect.top(), rect.width(), lh)
        if cell.missing:
            painter.setFont(self._italic)
            painter.setPen(theme.muted)
            painter.drawText(line, QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter,
                             self._ifm.elidedText(cell.text, QtCore.Qt.ElideRight, line.width()))
            return
        status = cell.status
        colour = theme.status(status) if status in ("ok", "warn") else theme.text
        x = line.left()
        swatch = wavelengthColour(cell.wavelength_nm)
        if swatch is not None:
            size = self._iconSize - 1
            top = line.top() + (lh - size) / 2
            painter.setPen(QtGui.QPen(theme.faint, 1))
            painter.setBrush(swatch)
            painter.drawEllipse(QtCore.QRectF(x + 0.5, top, size, size))
            painter.setBrush(QtCore.Qt.NoBrush)
            x += self._iconSize + 5
        elif status in self._icons and not self._icons[status].isNull():
            pixmap = self._icons[status]
            painter.drawPixmap(x, line.top() + (lh - self._iconSize) // 2, pixmap)
            x += self._iconSize + 4
        parts = self._split(cell, column)
        painter.setFont(self._font)
        if parts and edge:
            number, unit = parts
            tail = ((" " if unit != "%" else "") + unit) if unit else ""
            end = rect.left() + edge
            start = end - self._fm.horizontalAdvance(number + tail)
            painter.setPen(colour)
            painter.drawText(QtCore.QPoint(start, line.top() + (lh + self._fm.ascent() - self._fm.descent()) // 2),
                             number)
            if tail:
                painter.setPen(theme.muted if status not in ("ok", "warn") else colour)
                painter.drawText(QtCore.QPoint(start + self._fm.horizontalAdvance(number),
                                               line.top() + (lh + self._fm.ascent() - self._fm.descent()) // 2), tail)
            x = end
        elif wrap:
            room = QtCore.QRect(x, line.top() + (lh - self._fm.height()) // 2, rect.right() - x, rect.height())
            painter.setPen(colour)
            painter.drawText(room, int(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop | QtCore.Qt.TextWordWrap),
                             self._text(cell))
            if cell.secondary:
                bound = self._fm.boundingRect(QtCore.QRect(0, 0, room.width(), 10000),
                                              int(QtCore.Qt.TextWordWrap), self._text(cell))
                painter.setFont(self._small)
                painter.setPen(theme.muted)
                painter.drawText(QtCore.QRect(x, room.top() + bound.height(), room.width(), lh),
                                 QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop, cell.secondary)
            return
        elif edge and column in self._numeric:
            # A dash or a word in a column of numbers: at the numbers' edge.
            painter.setPen(colour)
            painter.drawText(QtCore.QRect(rect.left(), line.top(), edge, lh),
                             QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, self._text(cell))
            x = rect.left() + edge
        else:
            text = self._text(cell)
            room = rect.right() - x + 1 - self._secondaryWidth(cell)
            shown = self._fm.elidedText(text, QtCore.Qt.ElideRight, max(room, 10))
            painter.setPen(colour)
            textRect = QtCore.QRect(x, line.top(), max(room, 10), lh)
            painter.drawText(textRect, QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, shown)
            x += self._fm.horizontalAdvance(shown)
        if cell.secondary:
            painter.setFont(self._small)
            painter.setPen(theme.status(status) if status == "warn" else theme.muted)
            painter.drawText(QtCore.QRect(x + 6, line.top(), max(rect.right() - x - 5, 1), lh),
                             QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter,
                             self._sfm.elidedText(cell.secondary, QtCore.Qt.ElideRight, max(rect.right() - x - 5, 1)))

    # -- interaction ---------------------------------------------------------
    def _rowAt(self, pos) -> int:
        for row, band in self._plan(self.width()).rows:
            if band.contains(pos):
                return row
        return -1

    def mouseMoveEvent(self, event):
        row = self._rowAt(event.pos())
        if row != self._hoverRow:
            self._hoverRow = row
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hoverRow != -1:
            self._hoverRow = -1
            self.update()
        super().leaveEvent(event)

    def event(self, event):
        if event.type() == QtCore.QEvent.ToolTip:
            cell = self.cellAt(event.pos())
            if cell is not None:
                QtWidgets.QToolTip.showText(event.globalPos(), _cellTooltip(cell), self)
            else:
                QtWidgets.QToolTip.hideText()
                event.ignore()
            return True
        return super().event(event)

    def contextMenuEvent(self, event):
        cell = self.cellAt(event.pos())
        if cell is not None:
            self._view.cellMenu(cell, event.globalPos())


class _RasterGlyph(QtWidgets.QWidget):
    """The scanned field to scale: its aspect ratio, the fast axis drawn as
    lines and the slow axis as the step between them. Only drawn from the
    recorded lengths and pixel counts."""

    def __init__(self, raster: dict, theme: _Theme):
        super().__init__()
        self._raster = raster
        self._theme = theme
        self.setFixedSize(64, 56)
        fast, slow = raster["fast"], raster["slow"]
        unit = raster.get("unit", "")
        self.setToolTip(
            f"Scanned field to scale: fast axis {fast[0]} ({fast[1]:g} {unit}, {fast[2]} px) left to right, "
            f"slow axis {slow[0]} ({slow[1]:g} {unit}, {slow[2]} px) top to bottom."
        )

    def paintEvent(self, event):
        fast, slow = self._raster["fast"], self._raster["slow"]
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        box = QtCore.QRectF(9, 3, self.width() - 12, self.height() - 12)
        aspect = slow[1] / fast[1] if fast[1] else 1.0
        width, height = box.width(), box.width() * aspect
        if height > box.height():
            height, width = box.height(), box.height() / max(aspect, 1e-9)
        rect = QtCore.QRectF(box.left(), box.top(), max(width, 6), max(height, 6))
        painter.setPen(QtGui.QPen(self._theme.faint, 1))
        painter.setBrush(self._theme.hover)
        painter.drawRect(rect)
        lines = max(2, min(slow[2], 6))
        painter.setPen(QtGui.QPen(self._theme.muted, 1.2))
        for index in range(lines):
            y = rect.top() + (index + 0.5) * rect.height() / lines
            painter.drawLine(QtCore.QPointF(rect.left() + 3, y), QtCore.QPointF(rect.right() - 3, y))
        # Fast axis arrow below, slow axis arrow at the left.
        painter.setPen(QtGui.QPen(self._theme.muted, 1))
        y = rect.bottom() + 4.5
        painter.drawLine(QtCore.QPointF(rect.left(), y), QtCore.QPointF(rect.right(), y))
        painter.drawLine(QtCore.QPointF(rect.right() - 3, y - 2.5), QtCore.QPointF(rect.right(), y))
        painter.drawLine(QtCore.QPointF(rect.right() - 3, y + 2.5), QtCore.QPointF(rect.right(), y))
        x = rect.left() - 4.5
        painter.drawLine(QtCore.QPointF(x, rect.top()), QtCore.QPointF(x, rect.bottom()))
        painter.drawLine(QtCore.QPointF(x - 2.5, rect.bottom() - 3), QtCore.QPointF(x, rect.bottom()))
        painter.drawLine(QtCore.QPointF(x + 2.5, rect.bottom() - 3), QtCore.QPointF(x, rect.bottom()))
        painter.end()


def _iconLabel(icon_id: str, colour: QtGui.QColor, size: int, owner) -> QtWidgets.QLabel | None:
    pixmap = summaryIcon(icon_id, colour.name(), owner).pixmap(size, size)
    if pixmap.isNull():
        return None
    label = QtWidgets.QLabel()
    label.setPixmap(pixmap)
    label.setFixedSize(size, size)
    return label


class _CardFrame(QtWidgets.QFrame):
    """One card: an icon and a title, then its fields, tables and notes."""

    def __init__(self, card: SummaryCard, theme: _Theme, view: "MetadataSummaryView"):
        super().__init__()
        self.card = card
        self.setObjectName("summaryCard")
        self.setStyleSheet(
            f"#summaryCard {{ background-color: {theme.card.name()}; border: 1px solid {theme.faint.name()};"
            f" border-radius: 6px; }}"
        )
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Maximum)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 8)
        layout.setSpacing(6)

        header = QtWidgets.QHBoxLayout()
        header.setSpacing(6)
        status = "error" if card.error else ""
        title = QtWidgets.QLabel(card.title)
        size = _emphasise(title, 1.15)
        icon = _iconLabel(card.icon if not status else "error",
                          theme.status("error") if status else theme.muted, max(14, size + 3), self)
        if icon is not None:
            header.addWidget(icon)
        header.addWidget(title)
        header.addStretch(1)
        layout.addLayout(header)
        # Other can hold dozens of keys: folded to a count until asked for
        # (or until the filter finds something in it). The toggle sits on its
        # own line under the title: beside it, the title and the toggle text
        # together set the card's minimum width, and with a wider font that
        # no longer fits a narrow dock.
        self.toggle = None
        rows = sum(len(table.rows) for table in card.tables)
        if card.icon == "other" and rows > 3:
            self.toggle = QtWidgets.QToolButton()
            self.toggle.setCheckable(True)
            self.toggle.setAutoRaise(True)
            self.toggle.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
            self._rows = rows
            self.toggle.toggled.connect(self._onToggle)
            layout.addWidget(self.toggle, 0, QtCore.Qt.AlignLeft)

        self.tables: list[_SummaryTable] = []
        if card.error:
            error = QtWidgets.QLabel(card.error)
            error.setWordWrap(True)
            error.setStyleSheet(f"color: {theme.status('error').name()};")
            layout.addWidget(error)
        if card.fields:
            fields = _SummaryTable(["", ""], [[SummaryCell(label), cell] for label, cell in card.fields],
                                   theme, view, header=False, labelColumn=True)
            self.tables.append(fields)
            if card.raster:
                row = QtWidgets.QHBoxLayout()
                row.setSpacing(10)
                row.addWidget(_RasterGlyph(card.raster, theme), 0, QtCore.Qt.AlignTop)
                row.addWidget(fields, 1)
                layout.addLayout(row)
            else:
                layout.addWidget(fields)
        for table in card.tables:
            # Other is a list of keys and values: a form, the key as its label.
            asForm = card.icon == "other" and len(table.columns) == 2
            widget = _SummaryTable(table.columns, table.rows, theme, view, header=not asForm, labelColumn=asForm)
            self.tables.append(widget)
            layout.addWidget(widget)
        self.noteLabels = []
        for note in card.notes:
            label = QtWidgets.QLabel(note)
            label.setWordWrap(True)
            label.setStyleSheet(f"color: {theme.muted.name()};")
            layout.addWidget(label)
            self.noteLabels.append(label)
        if self.toggle is not None:
            self._onToggle(False)

    def isExpanded(self) -> bool:
        return self.toggle is None or self.toggle.isChecked()

    def _onToggle(self, checked: bool) -> None:
        self.toggle.setText("Hide keys" if checked else f"Show {self._rows} keys")
        self.toggle.setArrowType(QtCore.Qt.DownArrow if checked else QtCore.Qt.RightArrow)
        for table in self.tables:
            table.setVisible(checked)

    def applyFilter(self, needle: str) -> tuple[int, int]:
        titleMatches = bool(needle) and needle in self.card.title.lower()
        visible = total = 0
        for table in self.tables:
            v, t = table.filterRows(needle, titleMatches)
            visible += v
            total += t
            table.setVisible((v > 0 or not needle) and (self.isExpanded() or (bool(needle) and v > 0)))
        for label in self.noteLabels:
            label.setVisible(not needle or titleMatches or needle in label.text().lower())
        self.setVisible(not needle or titleMatches or visible > 0)
        return visible, total


class _ElidedLabel(QtWidgets.QLabel):
    """One line, elided to the width it is given (full text in the tooltip)."""

    def __init__(self, text: str):
        super().__init__()
        self._full = text
        self.setToolTip(text)
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        self.setText(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        shown = self.fontMetrics().elidedText(self._full, QtCore.Qt.ElideMiddle, max(self.width(), 20))
        if shown != self.text():
            self.setText(shown)


#: What the title line says about a source, by reader.
_READER_KINDS = {
    "imswitch-recording": "ImSwitch recording",
    "improcess-result": "ImProcess result",
}


class MetadataSummaryView(QtWidgets.QWidget):
    """Renders a :class:`~.metadata_summary.MetadataSummary`: a title line,
    then cards that flow into two columns when the panel is wide."""

    sigShowInAllMetadata = QtCore.Signal(str)
    #: Wider than this, the cards flow into two columns.
    TWO_COLUMNS_AT = 720

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._summary: MetadataSummary | None = None
        self._section = 0
        self._cards: list[_CardFrame] = []
        self._columns = 0
        self._needle = ""
        self._grid = []

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        self._content = None
        self.selector = QtWidgets.QComboBox()
        self._rebuild()

    # -- public --------------------------------------------------------------
    def setSummary(self, summary: MetadataSummary | None) -> None:
        self._summary = summary
        self._section = summary.default_section if summary is not None and summary.sections else 0
        self._rebuild()

    def summary(self) -> MetadataSummary | None:
        return self._summary

    def currentSection(self) -> int:
        return self._section

    def setSection(self, index: int) -> None:
        if self._summary is not None and 0 <= index < len(self._summary.sections):
            if len(self._summary.sections) > 1:
                self.selector.setCurrentIndex(index)
            else:
                self._onSection(index)

    def cardFrames(self) -> list[_CardFrame]:
        return list(self._cards)

    def tables(self) -> list[_SummaryTable]:
        return [table for card in self._cards for table in card.tables]

    def applyFilter(self, needle: str) -> tuple[int, int]:
        """Hide rows (and cards) without ``needle``; ``(matching, total)`` values."""
        self._needle = str(needle or "").strip().lower()
        visible = total = 0
        for card in self._cards:
            v, t = card.applyFilter(self._needle)
            visible += v
            total += t
        return visible, total

    def cellMenu(self, cell: SummaryCell, globalPos) -> None:
        menu = QtWidgets.QMenu(self)
        copyValue = menu.addAction("Copy value")
        copyKey = menu.addAction("Copy key" if len(cell.keys) <= 1 else "Copy keys")
        copyKey.setEnabled(bool(cell.keys))
        show = menu.addAction("Show in All metadata")
        show.setEnabled(bool(cell.paths))
        chosen = menu.exec_(globalPos)
        actions = {copyValue: "copy-value", copyKey: "copy-key", show: "show"}
        if chosen in actions:
            self.cellAction(cell, actions[chosen])

    def cellAction(self, cell: SummaryCell, action: str) -> None:
        """What the context menu does: ``copy-value``, ``copy-key`` or ``show``."""
        clipboard = QtWidgets.QApplication.clipboard()
        if action == "copy-value" and clipboard is not None:
            clipboard.setText(cell.full_text)
        elif action == "copy-key" and clipboard is not None:
            clipboard.setText("\n".join(cell.keys))
        elif action == "show" and cell.paths:
            self.sigShowInAllMetadata.emit(cell.paths[0])

    # -- building ------------------------------------------------------------
    def _onSection(self, index: int) -> None:
        if self._summary is None or index < 0 or index == self._section:
            return
        self._section = index
        self._rebuild()

    def _rebuild(self) -> None:
        self._cards = []
        self._grid = []
        theme = _Theme(self)
        content = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(8)
        summary = self._summary
        self.selector = QtWidgets.QComboBox()
        if summary is not None:
            section = summary.sections[self._section] if summary.sections else None
            layout.addWidget(self._titleLine(summary, section, theme))
            for note in summary.notes:
                label = QtWidgets.QLabel(note)
                label.setWordWrap(True)
                label.setStyleSheet(f"color: {theme.muted.name()};")
                layout.addWidget(label)
            cards = [_CardFrame(card, theme, self) for card in summary.cards]
            sectionCards = [_CardFrame(card, theme, self) for card in (section.cards if section else [])]
            self._cards = cards + sectionCards
            if cards:
                layout.addLayout(self._columnBlock(cards))
            if section is not None and section.heading:
                layout.addWidget(self._sectionHeader(summary, section, theme))
            if sectionCards:
                layout.addLayout(self._columnBlock(sectionCards))
        layout.addStretch(1)
        # The old content goes later: this may run inside a signal of the
        # selector it holds.
        old = self.scroll.takeWidget()
        if old is not None:
            old.hide()
            old.deleteLater()
        self._content = content
        self.scroll.setWidget(content)
        self._columns = 0
        self._reflow()
        if self._needle:
            self.applyFilter(self._needle)

    def _selectorRow(self, summary, theme) -> QtWidgets.QHBoxLayout | None:
        if len(summary.sections) <= 1:
            return None
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        label = QtWidgets.QLabel(f"{summary.selector_label}:")
        label.setStyleSheet(f"color: {theme.muted.name()};")
        for item in summary.sections:
            self.selector.addItem(item.label)
        self.selector.setCurrentIndex(self._section)
        self.selector.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
        self.selector.setMinimumContentsLength(6)
        self.selector.currentIndexChanged.connect(self._onSection)
        row.addWidget(label)
        row.addWidget(self.selector)
        row.addStretch(1)
        return row

    def _titleLine(self, summary, section, theme):
        frame = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(frame)
        layout.setContentsMargins(2, 0, 2, 2)
        layout.setSpacing(2)
        title = _ElidedLabel(summary.title)
        _emphasise(title, 1.4)
        layout.addWidget(title)
        kind = _READER_KINDS.get(summary.reader, "")
        if kind:
            subtitle = QtWidgets.QLabel(kind)
            subtitle.setStyleSheet(f"color: {theme.muted.name()};")
            layout.addWidget(subtitle)
        # A recording file's detectors are chosen here; a result's
        # recordings under the "Original recording" heading.
        if section is not None and not section.heading:
            row = self._selectorRow(summary, theme)
            if row is not None:
                layout.addLayout(row)
        return frame

    def _sectionHeader(self, summary, section, theme):
        frame = QtWidgets.QFrame()
        frame.setObjectName("summaryOriginal")
        frame.setStyleSheet(f"#summaryOriginal {{ border-top: 1px solid {theme.faint.name()}; }}")
        layout = QtWidgets.QVBoxLayout(frame)
        layout.setContentsMargins(2, 8, 2, 0)
        layout.setSpacing(3)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        label = _ElidedLabel(section.heading)
        size = _emphasise(label, 1.25)
        icon = _iconLabel("original", theme.muted, max(14, size + 3), frame)
        if icon is not None:
            row.addWidget(icon)
        row.addWidget(label, 1)
        layout.addLayout(row)
        explanation = QtWidgets.QLabel("The cards below describe the recording this result was made from, "
                                       "as it was recorded; Image above describes the result itself.")
        explanation.setWordWrap(True)
        explanation.setStyleSheet(f"color: {theme.muted.name()};")
        layout.addWidget(explanation)
        selector = self._selectorRow(summary, theme)
        if selector is not None:
            layout.addLayout(selector)
        return frame

    def _columnBlock(self, cards):
        block = QtWidgets.QHBoxLayout()
        block.setSpacing(8)
        left, right = QtWidgets.QVBoxLayout(), QtWidgets.QVBoxLayout()
        for column in (left, right):
            column.setSpacing(8)
            block.addLayout(column, 1)
        self._grid.append((cards, left, right, block))
        return block

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow()

    def _reflow(self) -> None:
        columns = 2 if self.width() >= self.TWO_COLUMNS_AT else 1
        if columns == self._columns:
            return
        self._columns = columns
        for cards, left, right, block in self._grid:
            for column in (left, right):
                while column.count():
                    column.takeAt(0)
            block.setStretch(1, 1 if columns == 2 else 0)
            block.setSpacing(8 if columns == 2 else 0)
            if columns == 1:
                for card in cards:
                    left.addWidget(card)
                left.addStretch(1)
                continue
            # Two columns in reading order: the first card left, then each
            # card to the shorter column (heights at half the width).
            half = max((self.width() - 30) // 2, 200)
            heights = [0, 0]
            for card in cards:
                target = 0 if heights[0] <= heights[1] else 1
                (left, right)[target].addWidget(card)
                layoutHeight = card.layout().totalHeightForWidth(half) if card.layout().hasHeightForWidth() \
                    else card.sizeHint().height()
                heights[target] += layoutHeight + 8
            left.addStretch(1)
            right.addStretch(1)


# Copyright (C) 2020-2026 ImSwitch developers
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
