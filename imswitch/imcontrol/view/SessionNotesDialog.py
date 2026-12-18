"""Free-text notes an operator attaches to this session's recordings.

Plenty of what matters about an experiment never reaches a widget: the power
measured in the back focal plane this morning, which coverslip batch is on the
stage, that the 561 line was behaving oddly after lunch. This dialog is the
place for it. Whatever it holds when a recording starts is written into that
recording's metadata, so the note travels with the data rather than with the
person who remembers it.

"Session" means until ImSwitch is closed: the text is deliberately not saved to
disk with the other widget state, because a note about today's alignment would
be a lie tomorrow.
"""

from qtpy import QtCore, QtWidgets


class SessionNotesDialog(QtWidgets.QDialog):
    """Modeless editor for the session note.

    Modeless on purpose -- the point is to jot something down *while* running
    an experiment, not to be locked out of the rest of the GUI first. The text
    is published on every keystroke, so what the box shows is always what the
    next recording will carry; there is no Apply button to forget.
    """

    #: (text) -- emitted whenever the note changes.
    sigNotesChanged = QtCore.Signal(str)
    #: (key, value) -- a metadata template field changed.
    sigFieldChanged = QtCore.Signal(str, str)

    def __init__(self, parent=None, *args, **kwargs):
        super().__init__(parent, *args, **kwargs)
        self.setWindowTitle('Session notes')
        self.setModal(False)

        self.informationLabel = QtWidgets.QLabel(
            'Free-text notes attached to the metadata of every recording and\n'
            'snapshot saved from now until ImSwitch is closed. Use it for what\n'
            'the rest of the GUI cannot capture, e.g. "measured 10 mW in the\n'
            'BFP for the 405 laser".\n'
            'Words starting with # (e.g. #mitochondria) become tags: ImProcess\n'
            'can then find every recording with that tag, in all subfolders.'
        )

        self.notesEdit = QtWidgets.QPlainTextEdit()
        self.notesEdit.setPlaceholderText('Notes about this session…')
        self.notesEdit.setTabChangesFocus(True)
        self.notesEdit.textChanged.connect(self._onTextChanged)

        self.statusLabel = QtWidgets.QLabel()
        self.statusLabel.setEnabled(False)

        self.buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Close, QtCore.Qt.Horizontal, self
        )
        self.clearButton = self.buttons.addButton(
            'Clear', QtWidgets.QDialogButtonBox.ResetRole
        )
        self.clearButton.clicked.connect(self.notesEdit.clear)
        self.buttons.rejected.connect(self.close)

        # The lab's metadata template (metadata_template.json): one input per
        # field, above the free text. Empty until setTemplate is called.
        self._template = None
        self._fieldInputs = {}
        self.fieldsBox = QtWidgets.QGroupBox('Fields')
        self.fieldsLayout = QtWidgets.QFormLayout(self.fieldsBox)
        self.fieldsBox.setVisible(False)

        layout = QtWidgets.QVBoxLayout()
        layout.addWidget(self.informationLabel)
        layout.addWidget(self.fieldsBox)
        layout.addWidget(self.notesEdit)
        layout.addWidget(self.statusLabel)
        layout.addWidget(self.buttons)
        self.setLayout(layout)

        self.resize(460, 320)
        self._updateStatus()

    def getNotes(self) -> str:
        return self.notesEdit.toPlainText()

    def setNotes(self, notes: str) -> None:
        """Show ``notes`` without re-announcing them as an edit."""
        text = '' if notes is None else str(notes)
        if text == self.notesEdit.toPlainText():
            return
        blocked = self.notesEdit.blockSignals(True)
        try:
            self.notesEdit.setPlainText(text)
        finally:
            self.notesEdit.blockSignals(blocked)
        self._updateStatus()

    def _onTextChanged(self) -> None:
        self._updateStatus()
        self.sigNotesChanged.emit(self.getNotes())

    def setTemplate(self, template) -> None:
        """Show one input per field of ``template`` (a MetadataTemplate);
        required ones are marked and named in the status line while empty."""
        while self.fieldsLayout.rowCount():
            self.fieldsLayout.removeRow(0)
        self._template, self._fieldInputs = template, {}
        for item in getattr(template, 'fields', ()):
            if item.choices:
                widget = QtWidgets.QComboBox()
                widget.addItems(['', *item.choices])
                widget.currentTextChanged.connect(lambda text, key=item.key: self._onFieldChanged(key, text))
            else:
                widget = QtWidgets.QLineEdit()
                widget.textChanged.connect(lambda text, key=item.key: self._onFieldChanged(key, text))
            widget.setToolTip(item.help or ('Required in every recording' if item.required else ''))
            self.fieldsLayout.addRow(f'{item.label}{" *" if item.required else ""}', widget)
            self._fieldInputs[item.key] = widget
        self.fieldsBox.setVisible(bool(self._fieldInputs))
        self._updateStatus()

    def fieldValues(self) -> dict:
        return {key: (widget.currentText() if isinstance(widget, QtWidgets.QComboBox) else widget.text())
                for key, widget in self._fieldInputs.items()}

    def setFieldValues(self, values) -> None:
        """Show ``values`` ({key: text}) without re-announcing them as edits."""
        for key, widget in self._fieldInputs.items():
            text = str((values or {}).get(key) or '')
            blocked = widget.blockSignals(True)
            try:
                if isinstance(widget, QtWidgets.QComboBox):
                    index = widget.findText(text)
                    if index < 0 and text:
                        widget.addItem(text)       # a value the choices no longer offer stays visible
                        index = widget.findText(text)
                    widget.setCurrentIndex(max(index, 0))
                else:
                    widget.setText(text)
            finally:
                widget.blockSignals(blocked)
        self._updateStatus()

    def _onFieldChanged(self, key: str, value: str) -> None:
        self._updateStatus()
        self.sigFieldChanged.emit(key, value)

    def _missingRequired(self) -> list:
        values = self.fieldValues()
        return [item.label for item in getattr(self._template, 'fields', ())
                if item.required and not str(values.get(item.key, '')).strip()]

    def _updateStatus(self) -> None:
        missing = self._missingRequired() if self._fieldInputs else []
        filled = any(str(v).strip() for v in self.fieldValues().values()) if self._fieldInputs else False
        if missing:
            self.statusLabel.setText('Recordings are refused until filled in: ' + ', '.join(missing) + '.')
        elif self.getNotes().strip() or filled:
            self.statusLabel.setText('Attached to new recordings.')
        else:
            self.statusLabel.setText('Empty — nothing is attached.')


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
