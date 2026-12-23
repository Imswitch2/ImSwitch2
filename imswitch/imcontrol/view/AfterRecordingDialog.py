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

import itertools
import os
import threading
from typing import Callable, Dict, List, Optional, Tuple

from qtpy import QtCore, QtWidgets

from imswitch.imcontrol.model import recording_actions as ra
from imswitch.imcommon.view.guitools import theme_tokens as tokens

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


class _SharedProbes:
    """At most one file-system probe thread per (kind, text), for every row of
    every dialog: a row, or a dialog opened again, that asks about a destination
    or script that is already being probed waits for that answer instead of
    starting a thread of its own (on a dead share none of them would end)."""

    _lock = threading.Lock()
    _waiting: Dict[Tuple[str, str], List[Callable[[list], None]]] = {}

    @classmethod
    def start(cls, key: Tuple[str, str], probe: Callable[[], list],
              callback: Callable[[list], None]) -> None:
        """``callback(problems)`` is called on the probe's thread when it answers."""
        with cls._lock:
            waiting = cls._waiting.get(key)
            if waiting is not None:
                waiting.append(callback)
                return
            cls._waiting[key] = [callback]
        threading.Thread(target=cls._run, args=(key, probe), daemon=True,
                         name='AfterRecordingDestinationCheck').start()

    @classmethod
    def _run(cls, key: Tuple[str, str], probe: Callable[[], list]) -> None:
        try:
            problems = list(probe())
        except Exception as error:  # noqa: BLE001
            problems = [f'{key[1]!r} could not be checked: {error}']
        with cls._lock:
            callbacks = cls._waiting.pop(key, [])
        for callback in callbacks:
            try:
                callback(problems)
            except Exception:  # noqa: BLE001 -- one dialog's end must not stop the others
                pass


_NOT_REACHABLE = 'not reachable (still checking)'


class AfterRecordingDialog(QtWidgets.QDialog):
    """Edit the list of after-recording actions; the controller saves it."""

    #: (list of AfterRecordingAction) -- the operator asked to save these.
    sigSaveRequested = QtCore.Signal(list)
    #: The operator asked to drop the script runs that are held.
    sigDiscardHeldRequested = QtCore.Signal()
    #: (ticket, problems): a background check of a copy destination or script has answered.
    _sigDestinationChecked = QtCore.Signal(int, list)
    #: How long a background check may take before the row says "not reachable
    #: (still checking)" (a share that hangs must not freeze the dialog).
    checkTimeoutMs = 3000

    def __init__(self, parent=None, *args, **kwargs):
        super().__init__(parent, *args, **kwargs)
        self.setWindowTitle('After recording')
        self.setModal(True)
        self._setup: Optional[str] = None
        self._extras: List[dict] = []  # per row: what the file holds that the dialog does not edit
        self._tickets = itertools.count(1)
        self._checking = {}  # ticket -> problem label awaiting that check
        self._checkTimer = QtCore.QTimer(self)
        self._checkTimer.setSingleShot(True)
        self._checkTimer.setInterval(400)
        self._checkTimer.timeout.connect(self._startChecks)
        self._sigDestinationChecked.connect(self._onDestinationChecked)

        intro = QtWidgets.QLabel(
            'What to do with the files a recording or a snapshot has written, as soon '
            'as they are closed. Stored in after_recording_actions.json on this '
            'computer and applied at once.\n'
            '• Copy: each file (a Zarr store as a whole) goes to the folder, which may '
            'contain {date} and {setup}. The copy is verified by size and sha256, '
            'never overwrites and never touches the original; it runs in the background, '
            'and waits while anything acquires unless “Also while acquiring” is ticked.\n'
            '• Run script: the script gets the inputs “paths” and “kind” '
            '(“recording” or “snap”). A script can move hardware, so it only starts '
            'when nothing acquires (recording, lapse, tiling run, scan, timelapse), never '
            'between the timepoints of a lapse; held runs start afterwards, once with all '
            'their paths.\n'
            '• A recording that stopped early is copied; scripts and “open in ImProcess” '
            'skip it unless “Also for recordings stopped early” is ticked. An aborted or '
            'failed recording, and a recording kept only in memory, run no action.')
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
        whileAcquiring = QtWidgets.QCheckBox('Also while acquiring')
        whileAcquiring.setChecked(action.copyWhileAcquiring)
        whileAcquiring.setToolTip('By default a copy waits until nothing acquires, so that it does '
                                  'not compete with the next recording for the disk. Tick this to '
                                  'copy at once.')
        optionsLayout.addWidget(whileAcquiring)
        options.whileAcquiring = whileAcquiring

        for column, widget in ((_C_ON, on), (_C_KIND, kind), (_C_APPLIES, applies),
                               (_C_TARGET, target), (_C_BROWSE, browse), (_C_OPTIONS, options),
                               (_C_PROBLEM, problem)):
            self.table.setCellWidget(row, column, widget)
        for signal in (on.toggled, kind.currentIndexChanged, applies.currentIndexChanged,
                       target.textChanged, stoppedEarly.toggled, whileAcquiring.toggled):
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
            copyWhileAcquiring=cell(row, _C_OPTIONS).whileAcquiring.isChecked(),
            extra=extra)

    def _refreshRows(self, *_args) -> None:
        for row in range(self.table.rowCount()):
            action = self._actionAt(row)
            usesTarget = action.kind in (ra.KIND_COPY, ra.KIND_SCRIPT)
            self.table.cellWidget(row, _C_OPTIONS).stoppedEarly.setVisible(
                action.kind in (ra.KIND_SCRIPT, ra.KIND_OPEN_IN_IMPROCESS))
            self.table.cellWidget(row, _C_OPTIONS).whileAcquiring.setVisible(
                action.kind == ra.KIND_COPY)
            self.table.cellWidget(row, _C_TARGET).setEnabled(usesTarget)
            self.table.cellWidget(row, _C_BROWSE).setEnabled(usesTarget)
            self.table.cellWidget(row, _C_TARGET).setPlaceholderText(
                'Folder, e.g. /nas/group/{setup}/{date}' if action.kind == ra.KIND_COPY else
                'Script file (.py)' if action.kind == ra.KIND_SCRIPT else '')
            label = self.table.cellWidget(row, _C_PROBLEM)
            if '_raw' in action.extra:
                problems = ['This entry of the file is not an action; it is kept as it is and not run.']
            else:
                # no file system on this thread: a share may hang; destinations are checked below
                problems = ra.validate(action, setup=self._setup, probe=False)
            label._wanted = None
            if not problems and '_raw' not in action.extra:
                if action.kind == ra.KIND_COPY and action.destination.strip():
                    try:
                        label._wanted = ('dir', ra.expandDestination(action.destination,
                                                                    setup=self._setup))
                    except ValueError:
                        pass
                elif action.kind == ra.KIND_SCRIPT and action.script.strip():
                    label._wanted = ('script', action.script.strip())
            label._syntax = problems
            self._showProblems(label)
        if any(self.table.cellWidget(r, _C_PROBLEM)._wanted is not None
               and self.table.cellWidget(r, _C_PROBLEM)._wanted != getattr(
                   self.table.cellWidget(r, _C_PROBLEM), '_checked', (None,))[0]
               for r in range(self.table.rowCount())):
            self._checkTimer.start()

    def _showProblems(self, label) -> None:
        """The row's problems: what the text says, then the destination check
        (``checking...``, its answer, or that it did not answer in time).
        ``label._wanted`` is ``(kind, text)``: ``'dir'`` or ``'script'``."""
        problems = list(label._syntax)
        wanted = label._wanted
        if wanted is not None:
            checked = getattr(label, '_checked', None)
            if checked is not None and checked[0] == wanted:
                problems.extend(checked[1])
            else:
                problems.append('checking the script…' if wanted[0] == 'script'
                                else 'checking the destination…')
        text = ' '.join(problems)
        label.setText(text)
        label.setToolTip(text)
        failed = [p for p in problems if not p.startswith('checking the ')]
        label.setStyleSheet(tokens.statusStyle('error' if failed else None))

    def _startChecks(self) -> None:
        """Ask a worker thread about each copy destination or script not checked
        yet (one thread per text, shared; see :class:`_SharedProbes`)."""
        for row in range(self.table.rowCount()):
            label = self.table.cellWidget(row, _C_PROBLEM)
            wanted = getattr(label, '_wanted', None)
            if wanted is None or getattr(label, '_checked', (None,))[0] == wanted \
                    or getattr(label, '_inFlight', None) == wanted:
                continue
            ticket = next(self._tickets)
            label._inFlight = wanted
            label._ticket = ticket
            self._checking[ticket] = label
            kind, text = wanted
            probe = ((lambda folder=text: ra.destinationProblems(folder)) if kind == 'dir'
                     else (lambda script=text: ra.scriptProblems(script)))
            _SharedProbes.start(wanted, probe,
                                lambda problems, t=ticket: self._answered(t, problems))
            QtCore.QTimer.singleShot(self.checkTimeoutMs, lambda t=ticket: self._onCheckTimeout(t))

    def _answered(self, ticket: int, problems: list) -> None:
        """On the probe's thread: hand the answer to the dialog's thread."""
        try:
            self._sigDestinationChecked.emit(ticket, problems)
        except RuntimeError:
            pass  # the dialog is gone

    def _onDestinationChecked(self, ticket: int, problems: list) -> None:
        label = self._checking.pop(ticket, None)
        if label is None:
            return
        try:
            if getattr(label, '_ticket', None) != ticket:
                return
            label._checked = (label._inFlight, list(problems))
            label._inFlight = None
            self._showProblems(label)
        except RuntimeError:
            pass  # the row was removed meanwhile

    def _onCheckTimeout(self, ticket: int) -> None:
        label = self._checking.get(ticket)
        if label is None:
            return
        try:
            if getattr(label, '_ticket', None) != ticket:
                return
            label._checked = (label._inFlight,
                              [f'The {"script" if label._wanted[0] == "script" else "destination"} is '
                               f'{_NOT_REACHABLE}: no answer within {self.checkTimeoutMs / 1000:g} s '
                               f'(is the share mounted?). It is looked at again when it is used.'])
            self._showProblems(label)
        except RuntimeError:
            pass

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
