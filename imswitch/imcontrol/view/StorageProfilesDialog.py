"""Preferences > Storage profiles…: create and edit the user's storage profiles.

A storage profile says how a recording's image data is compressed and
chunked (``model/storage_profiles.py``). The built-in ones are listed greyed
and cannot be changed; duplicate one to start from it. Edits are checked as
they are typed; the first error is shown under the form and Save stays
disabled until there is none. Save writes ``storage_profiles.json`` in the
config folder; the Recording panel then lists the new profiles.

All rules live in the Qt-free :class:`ProfileEditor`; this class only shows it.
"""
from __future__ import annotations

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcontrol.model import storage_profile_editor as _editor
from imswitch.imcontrol.model.storage_profiles import MAX_CHUNK_BYTES, StorageProfileError
from imswitch.imcommon.view.guitools import theme_tokens as tokens

_MAX_CHUNK_GIB = MAX_CHUNK_BYTES // 2 ** 30

_NAME_ROLE = QtCore.Qt.UserRole


class StorageProfilesDialog(QtWidgets.QDialog):
    """Edit the user storage profiles; Save writes the file itself."""

    #: The profiles file was written; the Recording panel refreshes its list.
    sigProfilesChanged = QtCore.Signal()

    def __init__(self, parent=None, *, path=None):
        super().__init__(parent)
        #: ``{old name: new name}`` of the profiles renamed by the last save.
        self.lastRenames = {}
        self._path = path
        self._editor = _editor.ProfileEditor(path)
        self._current = None          # name of the profile shown in the form
        self._loading = False
        self.setWindowTitle('Storage profiles')
        self.setModal(True)

        intro = QtWidgets.QLabel(
            'How recordings are compressed and chunked. Built-in profiles cannot '
            'be changed; duplicate one to start from it. Stored on this computer '
            'in storage_profiles.json (config folder).')
        intro.setWordWrap(True)

        self.profileList = QtWidgets.QListWidget()
        self.profileList.setMinimumWidth(190)
        self.newButton = QtWidgets.QPushButton('New')
        self.duplicateButton = QtWidgets.QPushButton('Duplicate')
        self.deleteButton = QtWidgets.QPushButton('Delete')
        buttonRow = QtWidgets.QHBoxLayout()
        for button in (self.newButton, self.duplicateButton, self.deleteButton):
            buttonRow.addWidget(button)
        left = QtWidgets.QVBoxLayout()
        left.addWidget(self.profileList)
        left.addLayout(buttonRow)

        self.nameEdit = QtWidgets.QLineEdit()
        self.codecBox = QtWidgets.QComboBox()
        self.codecBox.addItems(list(_editor.codec_choices()))
        self.levelEdit = QtWidgets.QLineEdit()
        self.levelEdit.setPlaceholderText('library default')
        self.shuffleBox = QtWidgets.QComboBox()
        self.shuffleBox.addItems(list(_editor.SHUFFLE_CHOICES))
        self.chunkEdit = QtWidgets.QLineEdit()
        self.chunkEdit.setPlaceholderText('0 = automatic')
        self.chunkEdit.setToolTip(
            'Frames per on-disk chunk. A chunk may hold at most '
            f'{_MAX_CHUNK_GIB} GiB (frame size x frames); a recording whose '
            'detector would exceed that is refused before it starts.')
        self.descriptionEdit = QtWidgets.QPlainTextEdit()
        self.descriptionEdit.setFixedHeight(60)
        self.builtinLabel = QtWidgets.QLabel('built-in: read-only, duplicate to change')
        self.builtinLabel.setVisible(False)
        self.errorLabel = QtWidgets.QLabel()
        self.errorLabel.setWordWrap(True)
        self.errorLabel.setStyleSheet(tokens.statusStyle('error'))
        self.noteLabel = QtWidgets.QLabel()
        self.noteLabel.setWordWrap(True)
        self.statusLabel = QtWidgets.QLabel()
        self.statusLabel.setWordWrap(True)

        form = QtWidgets.QFormLayout()
        form.addRow(self.builtinLabel)
        form.addRow('Name', self.nameEdit)
        form.addRow('Codec', self.codecBox)
        form.addRow('Level', self.levelEdit)
        form.addRow('Shuffle', self.shuffleBox)
        form.addRow('Chunk frames', self.chunkEdit)
        form.addRow('Description', self.descriptionEdit)
        self._formWidgets = (self.nameEdit, self.codecBox, self.levelEdit,
                             self.shuffleBox, self.chunkEdit, self.descriptionEdit)
        right = QtWidgets.QVBoxLayout()
        right.addLayout(form)
        right.addWidget(self.errorLabel)
        right.addWidget(self.noteLabel)
        right.addStretch(1)

        body = QtWidgets.QHBoxLayout()
        body.addLayout(left)
        body.addLayout(right, 1)

        self.buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel,
            QtCore.Qt.Horizontal, self)
        self.saveButton = self.buttons.button(QtWidgets.QDialogButtonBox.Save)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)

        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(body)
        layout.addWidget(self.statusLabel)
        layout.addWidget(self.buttons)
        self.resize(720, 420)

        self.profileList.currentItemChanged.connect(self._selectionChanged)
        self.newButton.clicked.connect(self.newProfile)
        self.duplicateButton.clicked.connect(self.duplicateProfile)
        self.deleteButton.clicked.connect(self.deleteProfile)
        self.nameEdit.textChanged.connect(self._formChanged)
        self.levelEdit.textChanged.connect(self._formChanged)
        self.chunkEdit.textChanged.connect(self._formChanged)
        self.codecBox.currentIndexChanged.connect(self._formChanged)
        self.shuffleBox.currentIndexChanged.connect(self._formChanged)
        self.descriptionEdit.textChanged.connect(self._formChanged)
        self.reload()

    # -- loading ---------------------------------------------------------

    def reload(self) -> None:
        """Start again from the file (called whenever the dialog is opened)."""
        self._editor = _editor.ProfileEditor(self._path)
        self._current = None
        self.statusLabel.setText(' | '.join(self._editor.load_problems))
        self.statusLabel.setVisible(bool(self._editor.load_problems))
        self._fillList(select=self._editor.names()[0])

    def _fillList(self, select=None) -> None:
        self._loading = True
        self.profileList.clear()
        for name in self._editor.names():
            builtin = self._editor.is_builtin(name)
            item = QtWidgets.QListWidgetItem(f'{name}  (built-in)' if builtin else name)
            item.setData(_NAME_ROLE, name)
            if builtin:
                item.setForeground(QtGui.QBrush(QtCore.Qt.gray))
            self.profileList.addItem(item)
        self._loading = False
        row = max(0, self._editor.names().index(select)) if select in self._editor.names() else 0
        self.profileList.setCurrentRow(row)
        self._show(self._editor.names()[row])

    def currentName(self):
        """The name of the profile shown in the form."""
        return self._current

    # -- selection and form ---------------------------------------------------

    def _selectionChanged(self, item, _previous) -> None:
        if self._loading or item is None:
            return
        self._show(item.data(_NAME_ROLE))

    def _show(self, name) -> None:
        profile = self._editor.get(name)
        if profile is None:
            return
        self._current = name
        builtin = self._editor.is_builtin(name)
        form = _editor.profile_to_form(profile)
        self._loading = True
        self.nameEdit.setText(form['name'])
        self.codecBox.setCurrentText(form['codec'])
        self.levelEdit.setText(form['level'])
        self.shuffleBox.setCurrentText(form['shuffle'])
        self.chunkEdit.setText(form['chunk_frames'])
        self.descriptionEdit.setPlainText(form['description'])
        self._loading = False
        for widget in self._formWidgets:
            widget.setEnabled(not builtin)
        self.builtinLabel.setVisible(builtin)
        self.deleteButton.setEnabled(not builtin)
        self._showResult(None, [])

    def form(self) -> dict:
        return {
            'name': self.nameEdit.text(),
            'codec': self.codecBox.currentText(),
            'level': self.levelEdit.text(),
            'shuffle': self.shuffleBox.currentText(),
            'chunk_frames': self.chunkEdit.text(),
            'description': self.descriptionEdit.toPlainText(),
        }

    def _formChanged(self, *_args) -> None:
        if self._loading or self._current is None or self._editor.is_builtin(self._current):
            return
        profile, errors = self._editor.validate(self._current, self.form())
        if profile is not None:
            self._editor.update(self._current, self.form())
            if profile.name != self._current:
                self._current = profile.name
                item = self.profileList.currentItem()
                item.setText(profile.name)
                item.setData(_NAME_ROLE, profile.name)
        self._showResult(profile, errors)

    def _showResult(self, profile, errors) -> None:
        """Inline errors; Save and list navigation wait for a valid form."""
        self.errorLabel.setText('\n'.join(errors))
        self.errorLabel.setVisible(bool(errors))
        notes = self._editor.format_notes(profile) if profile is not None else []
        self.noteLabel.setText('Not writable here: ' + ' | '.join(notes) if notes else '')
        self.noteLabel.setVisible(bool(notes))
        valid = not errors
        self.saveButton.setEnabled(valid)
        for widget in (self.profileList, self.newButton, self.duplicateButton):
            widget.setEnabled(valid)

    # -- buttons ---------------------------------------------------------

    def newProfile(self) -> None:
        self._fillList(select=self._editor.new().name)

    def duplicateProfile(self) -> None:
        if self._current is None:
            return
        self._fillList(select=self._editor.duplicate(self._current).name)

    def deleteProfile(self) -> None:
        if self._current is None or self._editor.is_builtin(self._current):
            return
        self._editor.delete(self._current)
        self._fillList(select=self._editor.names()[0])

    def save(self) -> None:
        if not self.saveButton.isEnabled():
            return
        renames = self._editor.renames()
        try:
            self._editor.save()
        except (StorageProfileError, OSError) as error:
            self.statusLabel.setText(f'Could not save the storage profiles: {error}')
            self.statusLabel.setVisible(True)
            return
        self.lastRenames = renames
        self.sigProfilesChanged.emit()
        self.accept()
