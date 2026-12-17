"""Preferences > After recording…: what ImControl does with the files a
recording or snap has written.

A short list of actions (copy, open in ImProcess, run a script), each with
an on/off box and what it applies to. They describe this computer and its
user, so they are kept in the user config folder
(``after_recording_actions.json``), not in a setup file. The dialog is
passive: the controller saves, and every row says at once why it could not
run (missing script, a destination that cannot be written, an unknown kind
from a newer file). An action with a problem can still be saved -- a NAS may
simply not be mounted yet -- and is reported when it would have run.
"""
from __future__ import annotations

import os
from typing import List, Optional

from qtpy import QtCore, QtWidgets

from imswitch.imcontrol.model import recording_actions as ra

_KIND_LABELS = {
    ra.KIND_COPY: 'Copy to folder',
    ra.KIND_OPEN_IN_IMPROCESS: 'Open in ImProcess',
    ra.KIND_SCRIPT: 'Run script',
}
_APPLIES_LABELS = {
    ra.APPLIES_BOTH: 'Recordings and snaps',
    ra.APPLIES_RECORDINGS: 'Recordings only',
    ra.APPLIES_SNAPS: 'Snaps only',
}
_COLUMNS = ('On', 'Action', 'Applies to', 'Folder or script', '', 'Options', 'Problem')
_C_ON, _C_KIND, _C_APPLIES, _C_TARGET, _C_BROWSE, _C_OPTIONS, _C_PROBLEM = range(7)


class AfterRecordingDialog(QtWidgets.QDialog):
    """Edit the list of after-recording actions; the controller saves it."""

    #: (list of AfterRecordingAction) -- the operator asked to save these.
    sigSaveRequested = QtCore.Signal(list)
    #: The operator asked to drop the script runs that are held.
    sigDiscardHeldRequested = QtCore.Signal()

    def __init__(self, parent=None, *args, **kwargs):
        super().__init__(parent, *args, **kwargs)
        self.setWindowTitle('After recording')
        self.setModal(True)
        self._setup: Optional[str] = None
        self._extras: List[dict] = []  # per row: what the file holds that the dialog does not edit

        intro = QtWidgets.QLabel(
            'What to do with the files a recording or a snapshot has written, as soon '
            'as they are closed. Stored in after_recording_actions.json on this '
            'computer and applied at once.\n'
            '• Copy: each file (a Zarr store as a whole) goes to the folder, which may '
            'contain {date} and {setup}. The copy is verified by size and sha256, '
            'never overwrites and never touches the original; it runs in the background.\n'
            '• Run script: the script gets the inputs “paths” and “kind” '
            '(“recording” or “snap”). A script can move hardware, so it only starts '
            'when no recording, lapse, tiling run or scan is running, never between the '
            'timepoints of a lapse; held runs start afterwards, in order.\n'
            '• An aborted or failed recording, and a recording kept only in memory, run '
            'no action.')
        intro.setWordWrap(True)

        self.table = QtWidgets.QTableWidget(0, len(_COLUMNS), self)
        self.table.setHorizontalHeaderLabels(list(_COLUMNS))
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(_C_TARGET, QtWidgets.QHeaderView.Stretch)
        header.setSectionResizeMode(_C_PROBLEM, QtWidgets.QHeaderView.Stretch)
        header.setSectionResizeMode(_C_OPTIONS, QtWidgets.QHeaderView.ResizeToContents)
        self.table.setMinimumHeight(180)

        self.addButton = QtWidgets.QPushButton('Add action')
        self.removeButton = QtWidgets.QPushButton('Remove selected')
        self.addButton.clicked.connect(lambda: self.addAction())
        self.removeButton.clicked.connect(self.removeSelected)

        self.discardButton = QtWidgets.QPushButton('Discard held script runs (0)')
        self.discardButton.setToolTip(
            'Script runs wait while anything acquires. If that wait will not end, drop them.')
        self.discardButton.clicked.connect(self.sigDiscardHeldRequested)

        self.statusLabel = QtWidgets.QLabel()
        self.statusLabel.setWordWrap(True)

        self.buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel,
            QtCore.Qt.Horizontal, self)
        self.buttons.accepted.connect(self._requestSave)
        self.buttons.rejected.connect(self.reject)

        edit = QtWidgets.QHBoxLayout()
        edit.addWidget(self.addButton)
        edit.addWidget(self.removeButton)
        edit.addStretch(1)
        edit.addWidget(self.discardButton)
        layout = QtWidgets.QVBoxLayout()
        layout.addWidget(intro)
        layout.addWidget(self.table)
        layout.addLayout(edit)
        layout.addWidget(self.statusLabel)
        layout.addWidget(self.buttons)
        self.setLayout(layout)
        self.resize(900, 0)
        self.setStatus('')
        self.setHeldRuns(0)

    # -- values ---------------------------------------------------------------

    def setActions(self, actions, problems=(), setup: Optional[str] = None) -> None:
        """Show the saved actions; ``problems`` are the file's own (unreadable...)."""
        self._setup = setup
        self.table.setRowCount(0)
        self._extras = []
        for action in actions:
            self.addAction(action)
        self.setStatus(' '.join(problems))

    def actions(self) -> List[ra.AfterRecordingAction]:
        return [self._actionAt(row) for row in range(self.table.rowCount())]

    def addAction(self, action: Optional[ra.AfterRecordingAction] = None) -> int:
        action = action or ra.AfterRecordingAction(kind=ra.KIND_COPY)
        row = self.table.rowCount()
        self.table.insertRow(row)
        self._extras.append(dict(action.extra))

        on = QtWidgets.QCheckBox()
        on.setChecked(action.enabled)
        on.setToolTip('Switch the action off without removing it.')
        kind = QtWidgets.QComboBox()
        for key, label in _KIND_LABELS.items():
            kind.addItem(label, key)
        if action.kind not in _KIND_LABELS:  # unknown or unreadable: kept, shown, refused
            kind.addItem(f'Unknown: {action.kind or "(not an action)"}', action.kind)
        kind.setCurrentIndex(kind.findData(action.kind))
        applies = QtWidgets.QComboBox()
        for key, label in _APPLIES_LABELS.items():
            applies.addItem(label, key)
        if action.appliesTo not in _APPLIES_LABELS:
            applies.addItem(f'Unknown: {action.appliesTo}', action.appliesTo)
        applies.setCurrentIndex(applies.findData(action.appliesTo))
        target = QtWidgets.QLineEdit(action.script if action.kind == ra.KIND_SCRIPT
                                     else action.destination)
        browse = QtWidgets.QPushButton('Browse…')
        problem = QtWidgets.QLabel()
        problem.setWordWrap(True)
        options = QtWidgets.QWidget()
        optionsLayout = QtWidgets.QVBoxLayout(options)
        optionsLayout.setContentsMargins(2, 0, 2, 0)
        stoppedEarly = QtWidgets.QCheckBox('Also for recordings stopped early')
        stoppedEarly.setChecked(action.includeStoppedEarly)
        stoppedEarly.setToolTip('A recording that ended before its planned end keeps what it '
                                'recorded. Copies always include it; a script or "open in '
                                'ImProcess" skips it unless this is ticked.')
        optionsLayout.addWidget(stoppedEarly)
        options.stoppedEarly = stoppedEarly

        for column, widget in ((_C_ON, on), (_C_KIND, kind), (_C_APPLIES, applies),
                               (_C_TARGET, target), (_C_BROWSE, browse), (_C_OPTIONS, options),
                               (_C_PROBLEM, problem)):
            self.table.setCellWidget(row, column, widget)
        for signal in (on.toggled, kind.currentIndexChanged, applies.currentIndexChanged,
                       target.textChanged, stoppedEarly.toggled):
            signal.connect(self._refreshRows)
        browse.clicked.connect(lambda _checked=False, w=browse: self._browse(w))
        self._refreshRows()
        return row

    def removeSelected(self) -> None:
        for row in sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(row)
            del self._extras[row]

    def setHeldRuns(self, count: int) -> None:
        """Show how many script runs are held; the button drops them."""
        self.discardButton.setText(f'Discard held script runs ({int(count)})')
        self.discardButton.setEnabled(int(count) > 0)

    def setStatus(self, text: str) -> None:
        self.statusLabel.setText(str(text or ''))
        self.statusLabel.setVisible(bool(text))

    # -- internals ------------------------------------------------------------

    def _actionAt(self, row: int) -> ra.AfterRecordingAction:
        cell = self.table.cellWidget
        kind = cell(row, _C_KIND).currentData()
        text = cell(row, _C_TARGET).text().strip()
        extra = self._extras[row]
        if '_raw' in extra:  # an entry that was not an action at all: written back as it was
            return ra.AfterRecordingAction(kind=kind, enabled=False, extra=extra)
        return ra.AfterRecordingAction(
            kind=kind, enabled=cell(row, _C_ON).isChecked(),
            destination=text if kind == ra.KIND_COPY else '',
            script=text if kind == ra.KIND_SCRIPT else '',
            appliesTo=cell(row, _C_APPLIES).currentData(),
            includeStoppedEarly=cell(row, _C_OPTIONS).stoppedEarly.isChecked(),
            extra=extra)

    def _refreshRows(self, *_args) -> None:
        for row in range(self.table.rowCount()):
            action = self._actionAt(row)
            usesTarget = action.kind in (ra.KIND_COPY, ra.KIND_SCRIPT)
            self.table.cellWidget(row, _C_OPTIONS).stoppedEarly.setVisible(
                action.kind in (ra.KIND_SCRIPT, ra.KIND_OPEN_IN_IMPROCESS))
            self.table.cellWidget(row, _C_TARGET).setEnabled(usesTarget)
            self.table.cellWidget(row, _C_BROWSE).setEnabled(usesTarget)
            self.table.cellWidget(row, _C_TARGET).setPlaceholderText(
                'Folder, e.g. /nas/group/{setup}/{date}' if action.kind == ra.KIND_COPY else
                'Script file (.py)' if action.kind == ra.KIND_SCRIPT else '')
            problems = ra.validate(action, setup=self._setup) if '_raw' not in action.extra else [
                'This entry of the file is not an action; it is kept as it is and not run.']
            label = self.table.cellWidget(row, _C_PROBLEM)
            label.setText(' '.join(problems))
            label.setToolTip(' '.join(problems))
            label.setStyleSheet('color: #b00020;' if problems else '')

    def _browse(self, button) -> None:
        row = next((r for r in range(self.table.rowCount())
                    if self.table.cellWidget(r, _C_BROWSE) is button), None)
        if row is None:
            return
        action = self._actionAt(row)
        current = os.path.expanduser(self.table.cellWidget(row, _C_TARGET).text().strip())
        if action.kind == ra.KIND_COPY:
            start = current if os.path.isdir(current) else os.path.expanduser('~')
            picked = QtWidgets.QFileDialog.getExistingDirectory(self, 'Copy files to', start)
        else:
            start = os.path.dirname(current) if current else os.path.expanduser('~')
            picked, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, 'Script to run on each file', start, 'Python scripts (*.py);;All files (*)')
        if picked:
            self.table.cellWidget(row, _C_TARGET).setText(picked)

    def _requestSave(self) -> None:
        # Not accept(): the controller closes the dialog once the file is
        # written, and leaves it open with the reason when it cannot be.
        self.sigSaveRequested.emit(self.actions())
