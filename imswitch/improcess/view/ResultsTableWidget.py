import csv
import io
import math

from qtpy import QtWidgets, QtCore, QtGui

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.view.compact_buttons import iconButton

# Row formatting is shared with imcontrol's Line Profile panel (one Profile
# widget for both apps), so it is defined once in the common layer.
from imswitch.imcommon.model.result_records import (  # noqa: F401
    format_table_value,
    merge_columns,
    records_to_csv,
)


def _coerce_cell(text: str):
    """Best-effort restore of a CSV cell's type: ""→None, int, float, else str.

    Keeps numeric columns numeric so a reloaded table can be plotted, while
    leaving genuine text (sample ids, paths) untouched.
    """
    if text == "":
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


def records_from_csv(text: str) -> tuple[list[str], list[dict]]:
    """Inverse of :func:`records_to_csv`: header row → columns, rows → records.

    Numeric-looking cells are coerced back to int/float; blanks become ``None``.
    """
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return [], []
    columns = [str(column) for column in rows[0]]
    records = []
    for row in rows[1:]:
        record = {
            column: (_coerce_cell(row[index]) if index < len(row) else None)
            for index, column in enumerate(columns)
        }
        records.append(record)
    return columns, records


#: The shortest a column-choice drop-down may get, in characters. Two of them
#: share a row, so each character here counts twice in the panel's minimum
#: width; five keeps that row inside a narrow dock with a wider font too.
COMBO_MIN_CHARS = 5

#: Margins around the panel's content, in pixels (left, top, right, bottom).
PANEL_MARGINS = (4, 4, 4, 4)

#: Gap between the small buttons of the table's toolbar, in pixels.
TOOLBAR_SPACING = 2


#: Where a row's first cell keeps the index of its record.
_RECORD_INDEX_ROLE = QtCore.Qt.UserRole + 1


class _SortableItem(QtWidgets.QTableWidgetItem):
    """A cell that sorts by its number when it holds one, else by its text.

    Without this a click on a header sorts "10" before "2".
    """

    def __init__(self, text: str, number: float | None):
        super().__init__(text)
        self._number = number

    def sortKey(self) -> tuple:
        """Blanks first, then numbers by value, then text without regard to case."""
        text = self.text()
        if self._number is not None:
            return (1, self._number, "")
        if text == "":
            return (0, 0.0, "")
        return (2, 0.0, text.lower())

    def __lt__(self, other) -> bool:  # noqa: D105 - Qt sort hook
        if isinstance(other, _SortableItem):
            return self.sortKey() < other.sortKey()
        return self.text() < other.text()


def _number_of(value) -> float | None:
    """The finite number ``value`` stands for, or None (text, blank, NaN, bool)."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class ResultsTableWidget(QtWidgets.QWidget):
    """Reusable results table widget that renders columns + list-of-dict records, supports filtering, and exports to CSV."""

    #: Emitted with a plot ``spec`` dict (see ``model.table_plots``) when the
    #: user requests a plot from the optional plot-control row.
    sigPlotRequested = QtCore.Signal(dict)

    _PLOT_TYPES = (
        ("Histogram", "histogram"),
        ("Line (X→Y)", "line"),
        ("Scatter (X→Y)", "scatter"),
        ("2D histogram", "hist2d"),
        ("PCA / UMAP…", "reduce"),
    )

    def __init__(
        self, *args, show_filter=True, show_csv=True, show_plot=False, show_copy=True, show_clear=False,
        **kwargs
    ):
        super().__init__(*args, **kwargs)

        self._columns: list[str] = []
        self._records: list[dict] = []
        self._current_filter = ""
        self._show_plot = show_plot
        # Only a header click may request sorting. Enabling QTableWidget's
        # automatic sorting during publication can block the GUI in Qt.
        self._sort_column_name: str | None = None
        self._sort_order = QtCore.Qt.AscendingOrder

        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(*PANEL_MARGINS)
        self.setLayout(layout)

        # One row for everything that is not the table or a plot: the filter
        # takes the width, the buttons are one square each.
        toolbar = QtWidgets.QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(TOOLBAR_SPACING)
        if show_filter:
            self.filterEdit = QtWidgets.QLineEdit()
            self.filterEdit.setPlaceholderText("Filter...")
            self.filterEdit.textChanged.connect(self._on_filter_changed)
            toolbar.addWidget(self.filterEdit, 1)
        else:
            toolbar.addStretch(1)

        if show_copy:
            self.copyButton = iconButton(
                "duplicate",
                "Copy",
                "Copy the selected cells, or the whole table when none are "
                "selected, as tab-separated text (Ctrl+C)",
            )
            self.copyButton.clicked.connect(self.copy_to_clipboard)
            toolbar.addWidget(self.copyButton)
        if show_csv:
            self.csvButton = iconButton(
                instrumentIcon('export'), "Save CSV…", "Save the table as a CSV file"
            )
            self.csvButton.clicked.connect(self._on_save_csv)
            self.loadCsvButton = iconButton(
                instrumentIcon('import'),
                "Load CSV…",
                "Replace the table with the contents of a CSV file",
            )
            self.loadCsvButton.clicked.connect(self._on_load_csv)
            toolbar.addWidget(self.csvButton)
            toolbar.addWidget(self.loadCsvButton)
        if show_clear:
            self.clearButton = iconButton(
                instrumentIcon('clear'),
                "Clear",
                "Remove the selected rows, or every row when none are selected "
                "(Delete). Only the table changes; no result or file is touched.",
            )
            self.clearButton.clicked.connect(self.clear_selected_or_all)
            toolbar.addWidget(self.clearButton)
        if show_filter or show_copy or show_csv or show_clear:
            layout.addLayout(toolbar)

        # The plot controls sit above the table: below it they fall out of
        # sight in a short dock, and a long table pushes them away.
        if show_plot:
            self.plotRow = self._make_plot_controls()
            # Nothing to plot until there is a table.
            self.plotRow.setVisible(False)
            layout.addWidget(self.plotRow)

        self.table = self._make_result_table()
        self.table.horizontalHeader().sectionClicked.connect(self._sort_on_header_clicked)
        layout.addWidget(self.table)

        # Ctrl+C copies even where the button is left out.
        QtWidgets.QShortcut(
            QtGui.QKeySequence.Copy, self.table, self.copy_to_clipboard
        ).setContext(QtCore.Qt.WidgetShortcut)
        if show_clear:
            QtWidgets.QShortcut(
                QtGui.QKeySequence.Delete, self.table, self.remove_selected_rows
            ).setContext(QtCore.Qt.WidgetShortcut)

    def _make_result_table(self) -> QtWidgets.QTableWidget:
        """Creates a QTableWidget configured exactly like the reference implementation."""
        table = QtWidgets.QTableWidget(0, 0)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        table.setAlternatingRowColors(True)
        # Keep Qt's automatic sorting disabled, including while rows are
        # published. Header clicks still sort explicitly via sortItems().
        table.setSortingEnabled(False)
        table.horizontalHeader().setSectionsClickable(True)
        table.horizontalHeader().setSortIndicatorShown(False)
        return table

    def _sort_on_header_clicked(self, column: int) -> None:
        """Honor explicit user sorting without enabling automatic sorting."""
        if not 0 <= column < len(self._columns):
            return
        name = self._columns[column]
        if self._sort_column_name == name and self._sort_order == QtCore.Qt.AscendingOrder:
            self._sort_order = QtCore.Qt.DescendingOrder
        else:
            self._sort_order = QtCore.Qt.AscendingOrder
        self._sort_column_name = name
        self._apply_requested_sort()
        # Row visibility may be tied to indices rather than table items.
        if self._current_filter:
            self.apply_filter(self._current_filter)

    def _apply_requested_sort(self) -> None:
        """Restore a manually selected sort after refreshing table contents."""
        name = self._sort_column_name
        if name is None:
            return
        if name not in self._columns:
            self._sort_column_name = None
            self.table.horizontalHeader().setSortIndicatorShown(False)
            return
        column = self._columns.index(name)
        self.table.sortItems(column, self._sort_order)
        header = self.table.horizontalHeader()
        header.setSortIndicator(column, self._sort_order)
        header.setSortIndicatorShown(True)
    
    def get_columns(self) -> list[str]:
        """Current column names (copy)."""
        return list(self._columns)

    def get_records(self) -> list[dict]:
        """Current records (copy of the list; dicts are shared by reference)."""
        return list(self._records)

    def numeric_columns(self) -> list[str]:
        """Columns holding at least one finite numeric value, in display order."""
        from imswitch.improcess.model.table_plots import numeric_columns
        return numeric_columns(self._columns, self._records)

    def set_records(self, columns, records):
        """Replace state, repaint table, re-apply current filter."""
        self._columns = [str(col) for col in columns]
        self._records = list(records)
        self._repaint_table()
        self.apply_filter(self._current_filter)
    
    def append_records(self, columns, records):
        """Append only new rows when the existing table schema is unchanged.

        Changing the column schema is uncommon (e.g. mixing processor types)
        and still uses the safe full repaint path so historical rows receive
        blank cells in new columns. The normal batch-results path never clears
        and recreates previously displayed items.
        """
        incoming = list(records)
        merged = merge_columns(self._columns, columns)
        if merged != self._columns:
            self._columns = merged
            self._records.extend(incoming)
            self._repaint_table()
            self.apply_filter(self._current_filter)
            return
        if not incoming:
            return

        first_row = self.table.rowCount()
        first_record = len(self._records)
        self._records.extend(incoming)
        self.table.setRowCount(first_row + len(incoming))
        for offset, record in enumerate(incoming):
            for column_index, column in enumerate(self._columns):
                value = record.get(column, "")
                item = _SortableItem(format_table_value(value), _number_of(value))
                if column_index == 0:
                    item.setData(_RECORD_INDEX_ROLE, first_record + offset)
                self.table.setItem(first_row + offset, column_index, item)

        self.table.resizeColumnsToContents()
        if self._sort_column_name is not None:
            self._apply_requested_sort()
            # Sorting moves rows; recalculate any hidden-row state afterwards.
            self.apply_filter(self._current_filter)
        elif self._current_filter:
            self._filter_rows(first_row, self.table.rowCount())
        if self._show_plot:
            self._refresh_plot_controls()
    
    def clear_records(self):
        """Empty state + repaint."""
        self._columns = []
        self._records = []
        self._sort_column_name = None
        self.table.horizontalHeader().setSortIndicatorShown(False)
        self._repaint_table()
    
    def remove_selected_rows(self) -> int:
        """Remove the selected rows from the table; returns how many went.

        A sorted table shows its rows in another order than the records are
        kept in, so each row carries the index of its record.
        """
        rows = {index.row() for index in self.table.selectedIndexes()}
        gone = set()
        for row in rows:
            item = self.table.item(row, 0)
            index = item.data(_RECORD_INDEX_ROLE) if item is not None else None
            if isinstance(index, int) and 0 <= index < len(self._records):
                gone.add(index)
        if not gone:
            return 0
        self._records = [r for i, r in enumerate(self._records) if i not in gone]
        if not self._records:
            self.clear_records()
        else:
            self._repaint_table()
            self.apply_filter(self._current_filter)
        return len(gone)

    def clear_selected_or_all(self) -> None:
        """The Clear button: the selected rows, or the whole table without a selection."""
        if not self.remove_selected_rows():
            self.clear_records()

    def apply_filter(self, query: str):
        """Public; hides non-matching rows (case-insensitive substring across all columns)."""
        self._current_filter = query
        self._filter_rows(0, self.table.rowCount())

    def _filter_rows(self, start: int, stop: int) -> None:
        """Apply the active filter to a row range (new rows on append)."""
        query_lower = str(self._current_filter).strip().lower()
        for row in range(start, stop):
            if not query_lower:
                self.table.setRowHidden(row, False)
                continue
            match = False
            for column in range(self.table.columnCount()):
                item = self.table.item(row, column)
                if item is not None and query_lower in item.text().lower():
                    match = True
                    break
            self.table.setRowHidden(row, not match)
    
    def to_csv(self, path):
        """Write records_to_csv(self._columns, self._records) to path."""
        csv_text = records_to_csv(self._columns, self._records)
        with open(path, "w", encoding="utf-8") as f:
            f.write(csv_text)

    def from_csv(self, path):
        """Replace the table contents with the records parsed from a CSV file."""
        with open(path, "r", encoding="utf-8") as f:
            columns, records = records_from_csv(f.read())
        self.set_records(columns, records)
    
    def copy_text(self) -> str:
        """The selected cells, or the whole table when none are selected, as tab-separated text.

        A selection gives its cells only, rows and columns in the order shown.
        The whole table gives a header line and the rows that are not filtered
        out, in the order shown.
        """
        table = self.table
        selected = table.selectedIndexes()
        if selected:
            rows = sorted({index.row() for index in selected}, key=table.visualRow)
            columns = sorted({index.column() for index in selected}, key=table.horizontalHeader().visualIndex)
            chosen = {(index.row(), index.column()) for index in selected}
            lines = [
                [self._cell_text(row, column) if (row, column) in chosen else "" for column in columns]
                for row in rows
            ]
        else:
            header = table.horizontalHeader()
            columns = sorted(range(table.columnCount()), key=header.visualIndex)
            rows = [
                row
                for row in sorted(range(table.rowCount()), key=table.verticalHeader().visualIndex)
                if not table.isRowHidden(row)
            ]
            lines = [[self._column_name(column) for column in columns]]
            lines += [[self._cell_text(row, column) for column in columns] for row in rows]
        return "\n".join("\t".join(line) for line in lines)

    def copy_to_clipboard(self) -> None:
        """Put :meth:`copy_text` on the clipboard."""
        QtWidgets.QApplication.clipboard().setText(self.copy_text())

    def _cell_text(self, row: int, column: int) -> str:
        item = self.table.item(row, column)
        text = item.text() if item is not None else ""
        # A tab or a line break inside a cell would shift the others.
        return " ".join(text.split("\t")).replace("\n", " ")

    def _column_name(self, column: int) -> str:
        item = self.table.horizontalHeaderItem(column)
        return item.text() if item is not None else ""

    def _repaint_table(self):
        """Repaint helper mirrors _set_table_records."""
        self.table.clear()
        self.table.setColumnCount(len(self._columns))
        self.table.setRowCount(len(self._records))
        self.table.setHorizontalHeaderLabels([str(column) for column in self._columns])
        
        for row_index, record in enumerate(self._records):
            for column_index, column in enumerate(self._columns):
                value = record.get(column, "")
                item = _SortableItem(format_table_value(value), _number_of(value))
                if column_index == 0:
                    item.setData(_RECORD_INDEX_ROLE, row_index)
                self.table.setItem(row_index, column_index, item)
        
        self.table.resizeColumnsToContents()
        self._apply_requested_sort()

        if self._show_plot:
            self._refresh_plot_controls()

    def _make_plot_controls(self) -> QtWidgets.QWidget:
        self.plotTypeCombo = QtWidgets.QComboBox()
        for label, _kind in self._PLOT_TYPES:
            self.plotTypeCombo.addItem(label)
        self.plotTypeCombo.setToolTip("What to plot from the table into the Graph panel")
        self.plotXCombo = QtWidgets.QComboBox()
        self.plotYCombo = QtWidgets.QComboBox()
        # Column names can be long; the drop-down list still shows them whole.
        for combo in (self.plotTypeCombo, self.plotXCombo, self.plotYCombo):
            combo.setSizeAdjustPolicy(
                QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setMinimumContentsLength(COMBO_MIN_CHARS)
        self.plotXLabel = QtWidgets.QLabel("X")
        self.plotYLabel = QtWidgets.QLabel("Y")
        self.plotButton = iconButton(
            instrumentIcon('graph'), "Plot", "Plot this into the Graph panel"
        )
        self.plotButton.setEnabled(False)

        self.plotTypeCombo.currentIndexChanged.connect(self._update_plot_controls)
        self.plotButton.clicked.connect(self._on_plot_clicked)

        # The plot type and the button first, the columns on a row of their
        # own, so a narrow dock never has to fit all of them side by side.
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(self.plotTypeCombo, 0, 0, 1, 4)
        grid.addWidget(self.plotButton, 0, 4)
        grid.addWidget(self.plotXLabel, 1, 0)
        grid.addWidget(self.plotXCombo, 1, 1)
        grid.addWidget(self.plotYLabel, 1, 2)
        grid.addWidget(self.plotYCombo, 1, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        container = QtWidgets.QWidget()
        container.setLayout(grid)
        return container

    def _current_plot_kind(self) -> str:
        index = self.plotTypeCombo.currentIndex()
        if 0 <= index < len(self._PLOT_TYPES):
            return self._PLOT_TYPES[index][1]
        return "histogram"

    def _refresh_plot_controls(self) -> None:
        numeric = self.numeric_columns()
        for combo in (self.plotXCombo, self.plotYCombo):
            previous = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(numeric)
            if previous and combo.findText(previous) >= 0:
                combo.setCurrentText(previous)
            combo.blockSignals(False)
        # Default Y to a different column than X when possible.
        if self.plotYCombo.count() > 1 and self.plotYCombo.currentText() == self.plotXCombo.currentText():
            self.plotYCombo.setCurrentIndex(1)
        self.plotButton.setEnabled(bool(numeric))
        self.plotRow.setVisible(bool(self._columns))
        self._update_plot_controls()

    def _update_plot_controls(self, *_args) -> None:
        kind = self._current_plot_kind()
        needs_xy = kind in ("line", "scatter", "hist2d")
        needs_x = kind == "histogram"
        is_reduce = kind == "reduce"
        self.plotXLabel.setText("Column" if needs_x else "X")
        self.plotXCombo.setVisible(not is_reduce)
        self.plotXLabel.setVisible(not is_reduce)
        self.plotYCombo.setVisible(needs_xy)
        self.plotYLabel.setVisible(needs_xy)

    def _on_plot_clicked(self) -> None:
        kind = self._current_plot_kind()
        if kind == "reduce":
            self._request_dim_reduction()
            return
        x = self.plotXCombo.currentText()
        y = self.plotYCombo.currentText()
        if kind == "histogram":
            spec = {"kind": "histogram", "column": x}
        else:
            spec = {"kind": kind, "x_column": x, "y_column": y}
        self.sigPlotRequested.emit(spec)

    def _request_dim_reduction(self) -> None:
        from imswitch.improcess.view.TableDimReductionDialog import (
            TableDimReductionDialog,
        )

        spec = TableDimReductionDialog.get_spec(self.numeric_columns(), parent=self)
        if spec is not None:
            self.sigPlotRequested.emit(spec)

    def _on_filter_changed(self, text: str):
        """Internal filter QLineEdit calls this on textChanged."""
        self.apply_filter(text)
    
    def _on_save_csv(self):
        """Save-CSV button → QFileDialog.getSaveFileName → to_csv."""
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Save CSV",
            "",
            "CSV (*.csv)"
        )
        if path:
            self.to_csv(path)

    def _on_load_csv(self):
        """Load-CSV button → QFileDialog.getOpenFileName → from_csv (replaces)."""
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Load CSV",
            "",
            "CSV (*.csv)"
        )
        if path:
            self.from_csv(path)
