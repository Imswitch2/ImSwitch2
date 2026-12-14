"""The Sorter panel: file results, or the planes of a stack, by key press.

A passive view: it shows the settings, the progress and one button per
category, and turns the sorting keys into signals. ``SorterController`` keeps
the decisions (in :class:`~imswitch.improcess.model.sorter.SortSession`) and
shows the items.

The keys are local. They are read by an event filter installed on the
application only between Start and the end of the pass, and only for key
presses aimed at this panel, at the *key scope* widgets (the reconstruction
viewer, docked or floated) or at a separate image window showing data being
sorted, where they are consumed -- so napari's own Left/Right never also
moves a slider, and no key is taken from any other panel, at any time. Keys
typed into a text field, spin box or combo box, or in a dialog, are never
taken. After the last decision the category keys do nothing; Enter applies.
"""

from __future__ import annotations

from qtpy import QtCore, QtWidgets

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.model.sorter import (
    FAVORITE_NAME,
    MAX_CATEGORIES,
    MIN_CATEGORIES,
    MODE_RESULTS,
    MODE_STACK,
    clamp_category_count,
    default_category_names,
    first_removes_default,
    key_bindings,
    key_hint,
)
from imswitch.improcess.view.toolbar_tools import FlowLayout

PANEL_WIDTH_PX = 340

_DIGIT_KEYS = {getattr(QtCore.Qt, f"Key_{digit}"): str(digit) for digit in range(1, 10)}
_NAMED_KEYS = {QtCore.Qt.Key_Left: "Left", QtCore.Qt.Key_Right: "Right"}
_APPLY_KEYS = (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter)
#: Widgets whose keys are typing, never sorting.
_TYPING_WIDGETS = (
    QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox,
    QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit,
)
#: Modifiers a sorting key may carry (the keypad's digits report this one).
_ALLOWED_MODIFIERS = QtCore.Qt.KeypadModifier


def _buttonText(name: str, index: int, count: int) -> str:
    return f"{name}  ({key_hint(index, count)})"


class SorterWidget(QtWidgets.QWidget):
    """Sort the results of the list, or the planes of the current stack."""

    sigStartRequested = QtCore.Signal()
    sigApplyRequested = QtCore.Signal()
    sigCancelRequested = QtCore.Signal()
    #: A category was chosen for the item on screen (its index).
    sigCategoryChosen = QtCore.Signal(int)
    sigBackRequested = QtCore.Signal()
    #: The mode combo moved (``MODE_RESULTS`` or ``MODE_STACK``).
    sigModeChanged = QtCore.Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._logger = initLogger(self, tryInheritParent=False)
        self._running = False
        self._filterInstalled = False
        self._scope: list[QtWidgets.QWidget] = []
        self._bindings: dict[str, int] = {}
        self._awaitingApply = False
        self._acceptsWindow = None
        self.setFocusPolicy(QtCore.Qt.StrongFocus)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # -- settings -------------------------------------------------------------
        self.settingsBox = QtWidgets.QWidget(self)
        form = QtWidgets.QFormLayout(self.settingsBox)
        form.setContentsMargins(0, 0, 0, 0)
        self.modeCombo = QtWidgets.QComboBox()
        self.modeCombo.addItem("Data objects", MODE_RESULTS)
        self.modeCombo.addItem("Current stack", MODE_STACK)
        self.modeCombo.setToolTip(
            "Data objects: go through the results of the list, one by one.\n"
            "Current stack: go through the planes of the result on screen."
        )
        form.addRow("Sort:", self.modeCombo)
        self.axisCombo = QtWidgets.QComboBox()
        self.axisCombo.setToolTip("The axis whose planes are sorted")
        self.axisLabel = QtWidgets.QLabel("Axis:")
        form.addRow(self.axisLabel, self.axisCombo)
        self.countSpin = QtWidgets.QSpinBox()
        self.countSpin.setRange(MIN_CATEGORIES, MAX_CATEGORIES)
        self.countSpin.setValue(MIN_CATEGORIES)
        self.countSpin.setToolTip(
            "How many categories. Keys 1..N choose one; Left is the first, Right the last."
        )
        form.addRow("Categories:", self.countSpin)
        self.namesGrid = QtWidgets.QGridLayout()
        self.namesGrid.setContentsMargins(0, 0, 0, 0)
        self.namesGrid.setHorizontalSpacing(4)
        self.namesGrid.setVerticalSpacing(2)
        self.nameEdits: list[QtWidgets.QLineEdit] = []
        self._keyLabels: list[QtWidgets.QLabel] = []
        form.addRow(self.namesGrid)
        self.firstRemovesCheck = QtWidgets.QCheckBox("First category removes")
        self.firstRemovesCheck.setToolTip(
            "Data objects: Apply removes the first category's results from the list "
            "(never a file).\nCurrent stack: the first category's planes go to no substack."
        )
        form.addRow(self.firstRemovesCheck)
        self.lastFavoritesCheck = QtWidgets.QCheckBox("Last category stars in the Session")
        self.lastFavoritesCheck.setToolTip(
            "Data objects, with a Session open: Apply marks the dataset of each "
            "result filed under the last category as a favorite (the star in "
            "the Session panel). The result keeps its name."
        )
        self.lastFavoritesCheck.toggled.connect(self._lastFavoritesChanged)
        self._sessionAvailable = False
        form.addRow(self.lastFavoritesCheck)
        layout.addWidget(self.settingsBox)

        # -- run buttons ------------------------------------------------------------
        runRow = QtWidgets.QHBoxLayout()
        self.startButton = QtWidgets.QPushButton("Start", icon=instrumentIcon("play"))
        self.startButton.setToolTip("Show the first item and start sorting")
        self.applyButton = QtWidgets.QPushButton("Apply", icon=instrumentIcon("apply"))
        self.applyButton.setToolTip(
            "Carry out the decisions so far; items not sorted go to no category"
        )
        self.cancelButton = QtWidgets.QPushButton("Cancel", icon=instrumentIcon("cancel"))
        self.cancelButton.setToolTip("Stop and forget every decision; nothing is changed")
        for button in (self.startButton, self.applyButton, self.cancelButton):
            runRow.addWidget(button)
        layout.addLayout(runRow)

        # -- progress ---------------------------------------------------------------
        self.progressLabel = QtWidgets.QLabel("")
        font = self.progressLabel.font()
        font.setBold(True)
        self.progressLabel.setFont(font)
        self.itemLabel = QtWidgets.QLabel("")
        self.itemLabel.setWordWrap(True)
        progressRow = QtWidgets.QHBoxLayout()
        progressRow.addWidget(self.progressLabel)
        progressRow.addWidget(self.itemLabel, 1)
        layout.addLayout(progressRow)
        self.countsLabel = QtWidgets.QLabel("")
        self.countsLabel.setWordWrap(True)
        layout.addWidget(self.countsLabel)

        # -- decisions --------------------------------------------------------------
        self.categoryButtons: list[QtWidgets.QPushButton] = []
        self.categoryRow = FlowLayout()
        layout.addLayout(self.categoryRow)
        self.backButton = QtWidgets.QPushButton("Back", icon=instrumentIcon("undo"))
        self.backButton.setToolTip("Step back one item to change its decision (Backspace)")
        self.backButton.clicked.connect(self.sigBackRequested)
        backRow = QtWidgets.QHBoxLayout()
        backRow.addWidget(self.backButton)
        backRow.addStretch(1)
        layout.addLayout(backRow)

        self.summaryLabel = QtWidgets.QLabel("")
        self.summaryLabel.setWordWrap(True)
        layout.addWidget(self.summaryLabel)
        layout.addStretch(1)

        self.modeCombo.currentIndexChanged.connect(self._modeChanged)
        self.countSpin.valueChanged.connect(self._countChanged)
        self.startButton.clicked.connect(self.sigStartRequested)
        self.applyButton.clicked.connect(self.sigApplyRequested)
        self.cancelButton.clicked.connect(self.sigCancelRequested)
        self.destroyed.connect(self._removeFilter)

        self._countChanged(self.countSpin.value())
        self._modeChanged()
        self.setRunning(False)

    # -- settings ---------------------------------------------------------------

    def mode(self) -> str:
        return self.modeCombo.currentData()

    def setMode(self, mode: str) -> None:
        index = self.modeCombo.findData(mode)
        if index >= 0:
            self.modeCombo.setCurrentIndex(index)

    def setCategoryCount(self, count: int) -> None:
        self.countSpin.setValue(clamp_category_count(count))

    def categoryNames(self) -> list[str]:
        defaults = default_category_names(len(self.nameEdits))
        return [
            edit.text().strip() or default
            for edit, default in zip(self.nameEdits, defaults)
        ]

    def settings(self) -> dict:
        """What Start needs: mode, axis (data index or None), names, first_removes."""
        return {
            "mode": self.mode(),
            "axis": self.axisCombo.currentData() if self.mode() == MODE_STACK else None,
            "names": self.categoryNames(),
            "first_removes": self.firstRemovesCheck.isChecked(),
            "last_favorites": self.lastFavorites(),
        }

    def lastFavorites(self) -> bool:
        """Whether the last category stars in the Session (results mode, Session open)."""
        return (
            self._sessionAvailable
            and self.mode() == MODE_RESULTS
            and self.lastFavoritesCheck.isChecked()
        )

    def setSessionAvailable(self, available: bool) -> None:
        """Offer the starring category only while a Session is open."""
        self._sessionAvailable = bool(available)
        self._updateFavoriteOption()

    def _updateFavoriteOption(self) -> None:
        offered = self._sessionAvailable and self.mode() == MODE_RESULTS
        self.lastFavoritesCheck.setVisible(offered)
        self._lastFavoritesChanged()

    def _lastFavoritesChanged(self, *_args) -> None:
        """Name the last category after what it does, unless the user named it."""
        if not self.nameEdits:
            return
        edit = self.nameEdits[-1]
        default = default_category_names(len(self.nameEdits))[-1]
        if self.lastFavorites():
            if edit.text().strip() in ("", default):
                edit.setText(FAVORITE_NAME)
        elif edit.text().strip() == FAVORITE_NAME:
            edit.setText(default)

    def setAxisChoices(self, choices) -> None:
        """``(index, label)`` of the axes the current stack can be sorted along."""
        previous = self.axisCombo.currentText()
        self.axisCombo.blockSignals(True)
        self.axisCombo.clear()
        for index, label in choices:
            self.axisCombo.addItem(str(label), int(index))
        found = self.axisCombo.findText(previous)
        self.axisCombo.setCurrentIndex(found if found >= 0 else 0)
        self.axisCombo.blockSignals(False)
        self._updateEnabled()

    def _modeChanged(self, *_args) -> None:
        stack = self.mode() == MODE_STACK
        self.axisLabel.setVisible(stack)
        self.axisCombo.setVisible(stack)
        self._updateFavoriteOption()
        self._updateEnabled()
        self.sigModeChanged.emit(self.mode())

    def _countChanged(self, count: int) -> None:
        count = clamp_category_count(count)
        while self.nameEdits:
            self.nameEdits.pop().deleteLater()
            self._keyLabels.pop().deleteLater()
        for index, name in enumerate(default_category_names(count)):
            keyLabel = QtWidgets.QLabel(key_hint(index, count))
            keyLabel.setToolTip("The keys of this category")
            edit = QtWidgets.QLineEdit(name)
            edit.setToolTip("The category's name (used for labels and substack names)")
            edit.textChanged.connect(self._namesChanged)
            row, column = divmod(index, 2)
            self.namesGrid.addWidget(keyLabel, row, 2 * column)
            self.namesGrid.addWidget(edit, row, 2 * column + 1)
            self.nameEdits.append(edit)
            self._keyLabels.append(keyLabel)
        self.firstRemovesCheck.setChecked(first_removes_default(count))
        self._bindings = key_bindings(count)
        self._lastFavoritesChanged()
        self._rebuildCategoryButtons()

    def _namesChanged(self, *_args) -> None:
        names = self.categoryNames()
        for index, (button, name) in enumerate(zip(self.categoryButtons, names)):
            button.setText(_buttonText(name, index, len(names)))

    def _rebuildCategoryButtons(self) -> None:
        while self.categoryButtons:
            button = self.categoryButtons.pop()
            self.categoryRow.removeWidget(button)
            button.deleteLater()
        names = self.categoryNames()
        for index, name in enumerate(names):
            button = QtWidgets.QPushButton(_buttonText(name, index, len(names)))
            button.setToolTip(f"File the item under {name} (key {key_hint(index, len(names))})")
            button.setFocusPolicy(QtCore.Qt.NoFocus)
            button.clicked.connect(lambda _checked=False, i=index: self.sigCategoryChosen.emit(i))
            self.categoryRow.addWidget(button)
            self.categoryButtons.append(button)
        self._updateEnabled()

    # -- running ----------------------------------------------------------------

    def isRunning(self) -> bool:
        return self._running

    def setRunning(self, running: bool) -> None:
        """Between Start and the end of a pass: lock the settings, offer the
        decisions and listen for the sorting keys."""
        self._running = bool(running)
        if self._running:
            self._installFilter()
            self.setFocus(QtCore.Qt.OtherFocusReason)
        else:
            self._removeFilter()
            self.setAwaitingApply(False)
            self.progressLabel.setText("")
            self.itemLabel.setText("")
            self.countsLabel.setText("")
        self._updateEnabled()

    def _updateEnabled(self) -> None:
        running = self._running
        self.settingsBox.setEnabled(not running)
        canStart = self.mode() != MODE_STACK or self.axisCombo.count() > 0
        self.startButton.setEnabled(not running and canStart)
        self.axisCombo.setEnabled(not running and self.axisCombo.count() > 1)
        self.applyButton.setEnabled(running)
        self.cancelButton.setEnabled(running)
        self.backButton.setEnabled(running)
        for button in self.categoryButtons:
            button.setEnabled(running and not self._awaitingApply)

    def showProgress(self, progress: str, item: str, counts: str, decided: int | None = None) -> None:
        """``12 / 80``, the item's name, the per-category counts; ``decided``
        is the category already chosen for this item (after Back)."""
        self.progressLabel.setText(progress)
        self.itemLabel.setText(item)
        self.countsLabel.setText(counts)
        for index, button in enumerate(self.categoryButtons):
            button.setDown(False)
            button.setStyleSheet("font-weight: bold;" if index == decided else "")

    def setSummary(self, text: str) -> None:
        self.summaryLabel.setText(text)

    # -- keys -------------------------------------------------------------------

    def setKeyScope(self, widgets, acceptsWindow=None) -> None:
        """Widgets besides this panel whose key presses sort while running
        (the reconstruction viewer), and ``acceptsWindow(window)``: whether a
        separate image window (window mode) takes the keys too."""
        self._scope = [widget for widget in widgets if widget is not None]
        self._acceptsWindow = acceptsWindow

    def setAwaitingApply(self, awaiting: bool) -> None:
        """Every item is decided: Apply (or Enter) is what comes next."""
        self._awaitingApply = bool(awaiting)
        self.applyButton.setDefault(self._awaitingApply)
        self.applyButton.setStyleSheet("font-weight: bold;" if self._awaitingApply else "")
        for button in self.categoryButtons:
            button.setEnabled(self._running and not self._awaitingApply)

    def isAwaitingApply(self) -> bool:
        return self._awaitingApply

    def bindings(self) -> dict[str, int]:
        return dict(self._bindings)

    def _installFilter(self) -> None:
        app = QtWidgets.QApplication.instance()
        if app is not None and not self._filterInstalled:
            app.installEventFilter(self)
            self._filterInstalled = True

    def _removeFilter(self, *_args) -> None:
        app = QtWidgets.QApplication.instance()
        if app is not None and self._filterInstalled:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass
        self._filterInstalled = False

    def _inScope(self, obj) -> bool:
        if not isinstance(obj, QtWidgets.QWidget):
            return False
        focus = QtWidgets.QApplication.focusWidget()
        for widget in (obj, focus):
            if isinstance(widget, _TYPING_WIDGETS):
                return False
        roots = [self, *self._scope]
        widget = obj
        while widget is not None:
            if isinstance(widget, QtWidgets.QDialog):
                return False
            if any(widget is root for root in roots):
                return True
            if self._acceptsWindow is not None and _isImageWindow(widget):
                try:
                    return bool(self._acceptsWindow(widget))
                except Exception:
                    return False
            widget = widget.parentWidget()
        return False

    def _action(self, event):
        """``("category", index)``, ``("back", None)`` or None for a key event."""
        modifiers = event.modifiers() & ~_ALLOWED_MODIFIERS
        if modifiers != QtCore.Qt.NoModifier:
            return None
        key = event.key()
        if key == QtCore.Qt.Key_Backspace:
            return ("back", None)
        if key in _APPLY_KEYS:
            return ("apply", None) if self._awaitingApply else None
        name = _NAMED_KEYS.get(key) or _DIGIT_KEYS.get(key)
        if name is None or name not in self._bindings:
            return None
        return ("category", self._bindings[name])

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress,
                        QtCore.QEvent.KeyRelease):
            return False
        if not self._running or not self._inScope(obj):
            return False
        action = self._action(event)
        if action is None:
            return False
        event.accept()
        if kind == QtCore.QEvent.ShortcutOverride:
            # Claim the key before any application shortcut does; the press
            # itself follows and is handled below.
            return True
        if kind == QtCore.QEvent.KeyPress and not event.isAutoRepeat():
            what, index = action
            try:
                if what == "back":
                    self.sigBackRequested.emit()
                elif what == "apply":
                    self.sigApplyRequested.emit()
                elif not self._awaitingApply:
                    self.sigCategoryChosen.emit(index)
            except Exception:
                self._logger.exception("Sorting key failed")
        # Consumed: the viewer (napari's Left/Right) and the focused widget
        # never see a sorting key while a pass runs, and a held key sorts once.
        return True


def _isImageWindow(widget) -> bool:
    """A separate ImProcess image window (window mode), without importing
    its pyqtgraph module when window mode is not in use."""
    import sys

    module = sys.modules.get("imswitch.improcess.view.image_window")
    cls = getattr(module, "ImageWindow", None) if module is not None else None
    return cls is not None and isinstance(widget, cls)


__all__ = ["PANEL_WIDTH_PX", "SorterWidget"]
