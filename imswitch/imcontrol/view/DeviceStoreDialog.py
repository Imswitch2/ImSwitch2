"""The device store: install device plugins and vendor packages from the GUI.

*Hardware > Install device packages…* in ImControl (and in the window shown
when a setup fails to load).  It fills ``ImSwitchConfig/python_packages`` of a
standalone installation, which until now was done with ``pip install
--target`` from another Python: the packages of
:mod:`imswitch.imcontrol.model.plugins.store_catalog`, any package on PyPI by
name, or a wheel file from a vendor.  What is in the folder is listed and can
be removed, whoever put it there.

The work (network, unpacking) runs on a worker thread, so a running
acquisition is not held up, and nothing takes effect before ImSwitch2 is
restarted: the running session keeps the modules it has imported.

A pip or source installation has no user packages folder on its import path;
there the dialog says so and installs nothing.
"""

from __future__ import annotations

import os
import sys

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.framework import Signal, Thread, Worker
from imswitch.imcommon.model import packagestore
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcontrol.model.plugins import store_catalog as catalog

_STATE_TEXT = {
    catalog.NOT_INSTALLED: 'Not installed',
    catalog.INSTALLED: 'Installed',
    catalog.UPDATE_AVAILABLE: 'Update available',
    catalog.UNAVAILABLE: 'Not available here',
    catalog.WRONG_PLATFORM: 'Not for this system',
}


class _Task(Worker):
    """Runs one callable on the worker thread."""

    sigReport = Signal(str)
    sigDone = Signal(object, str)  # result, error text ('' on success)

    def __init__(self, function):
        super().__init__()
        self._function = function

    def run(self):
        try:
            result = self._function(self.sigReport.emit)
        except packagestore.StoreError as exc:
            self.sigDone.emit(None, str(exc))
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.sigDone.emit(None, _describeFailure(exc))
        else:
            self.sigDone.emit(result, '')


def _describeFailure(exc: Exception) -> str:
    import urllib.error

    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError)):
        return (f'The download failed ({exc}). Check the internet connection of this '
                f'computer; without one, fetch the wheel elsewhere and use '
                f'"Install from file…".')
    if isinstance(exc, PermissionError):
        return (f'A file could not be written or moved ({exc}). Check that the user '
                f'packages folder is writable.')
    return f'{type(exc).__name__}: {exc}'


class DeviceStoreDialog(QtWidgets.QDialog):
    """Install, update and remove packages of the user packages folder.

    ``folder``: the packages folder (default ``ImSwitchConfig/python_packages``).
    ``enabled``: whether this ImSwitch2 uses that folder (default: a standalone
    bundle does).  ``restart``: called for *Restart now*; without it the
    dialog only says that a restart is needed.
    """

    sigChanged = Signal()

    def __init__(self, parent=None, *, folder=None, enabled=None, restart=None,
                 shippedFolder=None):
        super().__init__(parent)
        self._folder = folder or packagestore.defaultFolder()
        self._enabled = bool(getattr(sys, 'frozen', False)) if enabled is None else bool(enabled)
        self._restart = restart
        self._shippedFolder = shippedFolder
        self._newest: dict = {}
        self._thread = None
        self._task = None
        self._changed = False
        self._pending = (None, True)

        self.setWindowTitle('Device packages')
        self.setWindowFlag(QtCore.Qt.WindowContextHelpButtonHint, False)
        self.resize(1040, 620)
        layout = QtWidgets.QVBoxLayout(self)

        self.introLabel = QtWidgets.QLabel()
        self.introLabel.setWordWrap(True)
        self.introLabel.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(self.introLabel)

        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['Package', 'What it is', 'Status', ''])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.table.setWordWrap(True)
        self.table.setColumnWidth(0, 260)
        self.table.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        layout.addWidget(self.table, 1)

        self.restartBanner = QtWidgets.QFrame()
        self.restartBanner.setObjectName('deviceStoreRestartBanner')
        bannerLayout = QtWidgets.QHBoxLayout(self.restartBanner)
        bannerLayout.setContentsMargins(8, 6, 8, 6)
        self.restartLabel = QtWidgets.QLabel(
            'Restart ImSwitch2 to use the changes. This session keeps running with '
            'the packages it started with.')
        self.restartLabel.setWordWrap(True)
        bannerLayout.addWidget(self.restartLabel, 1)
        self.restartButton = QtWidgets.QPushButton('Restart now', icon=instrumentIcon('refresh'))
        self.restartButton.clicked.connect(self._restartNow)
        self.restartButton.setVisible(callable(restart))
        bannerLayout.addWidget(self.restartButton)
        self.restartBanner.setVisible(False)
        layout.addWidget(self.restartBanner)

        self.progressLabel = QtWidgets.QLabel()
        self.progressLabel.setWordWrap(True)
        layout.addWidget(self.progressLabel)
        self.progressBar = QtWidgets.QProgressBar()
        self.progressBar.setRange(0, 0)  # busy
        self.progressBar.setTextVisible(False)
        self.progressBar.setVisible(False)
        layout.addWidget(self.progressBar)

        buttons = QtWidgets.QHBoxLayout()
        self.pypiButton = QtWidgets.QPushButton('Install from PyPI…', icon=instrumentIcon('add'))
        self.pypiButton.setToolTip(
            'Install any package of the Python Package Index by its name, with the '
            'packages it needs that ImSwitch2 does not contain.')
        self.pypiButton.clicked.connect(self._installFromPyPI)
        self.fileButton = QtWidgets.QPushButton('Install from file…',
                                                icon=instrumentIcon('import'))
        self.fileButton.setToolTip(
            'Install wheel files (.whl), for a package a vendor hands out as a file '
            'or for a computer without internet.')
        self.fileButton.clicked.connect(self._installFromFiles)
        self.updatesButton = QtWidgets.QPushButton('Check for updates',
                                                   icon=instrumentIcon('refresh'))
        self.updatesButton.setToolTip('Ask PyPI for newer versions of the installed packages.')
        self.updatesButton.clicked.connect(self._checkForUpdates)
        self.folderButton = QtWidgets.QPushButton('Open folder', icon=instrumentIcon('open-folder'))
        self.folderButton.clicked.connect(self._openFolder)
        closeButton = QtWidgets.QPushButton('Close', icon=instrumentIcon('cancel'))
        closeButton.clicked.connect(self.close)
        for button in (self.pypiButton, self.fileButton, self.updatesButton):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(self.folderButton)
        buttons.addWidget(closeButton)
        layout.addLayout(buttons)

        self._actionButtons: list = []
        if os.path.isdir(self._folder):
            packagestore.purgeTrash(self._folder)
        self.refresh()

    # -- content --------------------------------------------------------------

    def refresh(self) -> None:
        """Rebuild the table from the folder."""
        if self._enabled:
            self.introLabel.setText(
                f'Device plugins and vendor packages for this ImSwitch2 '
                f'({packagestore.describePython()}). They are installed into '
                f'<b>{self._folder}</b> and used from the next start. Install only '
                f'what you trust: a package runs with full access to this computer.')
        else:
            self.introLabel.setText(
                'This ImSwitch2 runs from a Python environment, which has its own '
                'packages: install there with <b>pip install &lt;package&gt;</b>. The '
                'device store fills the user packages folder of the standalone '
                'installers, which this ImSwitch2 does not read.')
        rows = self._rows()
        self._actionButtons = []
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            nameItem = QtWidgets.QTableWidgetItem(row['name'])
            nameItem.setToolTip(row.get('tooltip', ''))
            self.table.setItem(index, 0, nameItem)
            self.table.setItem(index, 1, QtWidgets.QTableWidgetItem(row['description']))
            statusItem = QtWidgets.QTableWidgetItem(row['status'])
            statusItem.setToolTip(row.get('statusTip', ''))
            self.table.setItem(index, 2, statusItem)
            self.table.setCellWidget(index, 3, self._actionCell(row['actions']))
        self.table.resizeColumnToContents(2)
        self.table.resizeColumnToContents(3)
        self.table.resizeRowsToContents()
        self._setBusy(self._thread is not None)

    def _rows(self) -> list:
        rows = []
        covered = set()
        for entry in catalog.CATALOG:
            status = catalog.statusOf(entry, self._folder, shippedFolder=self._shippedFolder,
                                      newestVersions=self._newest)
            covered.update(packagestore.normalizeName(name) for name in entry.distributions)
            if status.state == catalog.WRONG_PLATFORM:
                continue
            description = entry.description
            if entry.also_needed:
                description += f'\nAlso needed: {entry.also_needed}'
            text = _STATE_TEXT[status.state]
            if status.state == catalog.INSTALLED and status.installedVersion:
                text = f'Installed ({status.installedVersion})'
            elif status.state == catalog.UPDATE_AVAILABLE:
                if status.availableVersion and status.availableVersion != status.installedVersion:
                    text += f'\n{status.installedVersion} → {status.availableVersion}'
                elif status.detail:
                    text += f'\n({status.detail})'
            actions = []
            if status.state == catalog.NOT_INSTALLED:
                actions.append(('Install', 'plugin-add', lambda _=False, e=entry: self._install(e)))
            elif status.state == catalog.UPDATE_AVAILABLE:
                actions.append(('Update', 'refresh', lambda _=False, e=entry: self._install(e)))
            if status.state in (catalog.INSTALLED, catalog.UPDATE_AVAILABLE):
                actions.append(('Remove', 'trash',
                                lambda _=False, e=entry: self._uninstallEntry(e)))
            managers = ', '.join(entry.managers)
            rows.append({
                'name': entry.name, 'description': description, 'status': text,
                'statusTip': status.detail, 'actions': actions,
                'tooltip': f'managerName in a setup file: {managers}' if managers else '',
            })
        for installed in packagestore.installedDistributions(self._folder):
            if installed.key in covered:
                continue
            if installed.installer == packagestore.INSTALLER_NAME:
                source = {'pypi': 'from PyPI', 'file': 'from a file',
                          'shipped': 'from ImSwitch2'}.get(installed.origin.get('source'), '')
                how = f'Installed here{" " + source if source else ""}'
            else:
                how = 'Installed by hand (pip)'
            newest = self._newest.get(installed.key)
            text = f'Installed ({installed.version})'
            actions = []
            if newest and catalog._isNewer(newest, installed.version):
                text = f'Update available\n{installed.version} → {newest}'
                actions.append(('Update', 'refresh', lambda _=False, n=installed.name:
                                self._runPyPI(n)))
            actions.append(('Remove', 'trash',
                            lambda _=False, n=installed.name: self._uninstallNamed(n)))
            rows.append({
                'name': installed.name,
                'description': f'{installed.summary}\n{how}'.strip(),
                'status': text, 'actions': actions,
                'tooltip': 'Imports as: ' + ', '.join(installed.topLevel),
            })
        return rows

    def _actionCell(self, actions) -> QtWidgets.QWidget:
        container = QtWidgets.QWidget()
        box = QtWidgets.QHBoxLayout(container)
        box.setContentsMargins(4, 2, 4, 2)
        box.setSpacing(4)
        for label, symbol, slot in actions:
            button = QtWidgets.QPushButton(label, icon=instrumentIcon(symbol))
            button.clicked.connect(slot)
            box.addWidget(button)
            self._actionButtons.append(button)
        box.addStretch(1)
        return container

    def _setBusy(self, busy: bool) -> None:
        self.progressBar.setVisible(busy)
        usable = self._enabled and not busy
        for button in (self.pypiButton, self.fileButton, self.updatesButton,
                       *self._actionButtons):
            button.setEnabled(usable)

    # -- running work ---------------------------------------------------------

    def _run(self, function, onDone=None, *, changes=True) -> None:
        """Run ``function(report)`` on a worker thread."""
        if self._thread is not None:
            return
        self._task = _Task(function)
        self._thread = Thread()
        self._task.moveToThread(self._thread)
        self._thread.started.connect(self._task.run)
        self._task.sigReport.connect(self.progressLabel.setText)
        # A bound method of this dialog, so the call is queued to the GUI
        # thread; a lambda would run on the worker thread.
        self._pending = (onDone, changes)
        self._task.sigDone.connect(self._finished)
        self._setBusy(True)
        self._thread.start()

    def _finished(self, result, error) -> None:
        onDone, changes = self._pending
        thread, self._thread, self._task = self._thread, None, None
        if thread is not None:
            thread.quit()
            thread.wait()
        if error:
            self.progressLabel.setText('')
            self.refresh()
            QtWidgets.QMessageBox.warning(self, 'Device packages', error)
            return
        if changes:
            self._changed = True
            self.restartBanner.setVisible(True)
            self.sigChanged.emit()
        self.refresh()
        if onDone is not None:
            onDone(result)

    def busy(self) -> bool:
        return self._thread is not None

    # -- actions --------------------------------------------------------------

    def _confirm(self, title: str, text: str) -> bool:
        reply = QtWidgets.QMessageBox.question(
            self, title, text,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No)
        return reply == QtWidgets.QMessageBox.Yes

    def _install(self, entry) -> None:
        parts = [f'Install {entry.name}?']
        if entry.requirements:
            parts.append('It is downloaded from PyPI (pypi.org): '
                         + ', '.join(entry.requirements) + '.')
        if entry.notice:
            parts.append(entry.notice)
        if not self._confirm('Install device package', '\n\n'.join(parts)):
            return

        def done(installed):
            names = ', '.join(f'{item.name} {item.version}' for item in installed) or 'nothing new'
            self.progressLabel.setText(f'Installed: {names}.')
            if entry.also_needed:
                QtWidgets.QMessageBox.information(
                    self, 'Device packages',
                    f'{entry.name} is installed.\n\nAlso needed, and not something '
                    f'ImSwitch2 can install: {entry.also_needed}')

        self._run(lambda report: catalog.installEntry(
            entry, self._folder, shippedFolder=self._shippedFolder, report=report), done)

    def _uninstallEntry(self, entry) -> None:
        if not self._confirmRemoval(entry.name, list(entry.distributions)):
            return
        self._run(lambda report: catalog.uninstallEntry(entry, self._folder),
                  lambda removed: self.progressLabel.setText(
                      'Removed: ' + ', '.join(item.name for item in removed) + '.'))

    def _uninstallNamed(self, name: str) -> None:
        if not self._confirmRemoval(name, [name]):
            return
        self._run(lambda report: packagestore.uninstall(name, self._folder),
                  lambda removed: self.progressLabel.setText(f'Removed: {removed.name}.'))

    def _confirmRemoval(self, label: str, names: list) -> bool:
        text = f'Remove {label} from the user packages folder?'
        inUse = []
        for name in names:
            installed = packagestore.findInstalled(name, self._folder)
            if installed is not None:
                inUse += packagestore.modulesInUse(installed)
        if inUse:
            text += (f'\n\nThis session is using it ({", ".join(sorted(set(inUse)))}) and '
                     f'keeps doing so until ImSwitch2 is restarted.')
        return self._confirm('Remove device package', text)

    def _installFromPyPI(self) -> None:
        text, accepted = QtWidgets.QInputDialog.getText(
            self, 'Install from PyPI',
            'Package name as on pypi.org, optionally with a version\n'
            '(for example  pyserial  or  zhinst-toolkit>=0.8):')
        text = text.strip()
        if not accepted or not text:
            return
        if not self._confirm(
                'Install from PyPI',
                f'Download and install {text} from PyPI, with the packages it needs '
                f'that ImSwitch2 does not contain?\n\nA package runs with full access '
                f'to this computer. Install only what you trust.'):
            return
        self._runPyPI(text)

    def _runPyPI(self, requirement: str) -> None:
        def work(report):
            return packagestore.installFromPyPI(requirement, self._folder, report=report)

        def done(result):
            installed, plan = result
            names = ', '.join(f'{item.name} {item.version}' for item in installed)
            text = f'Installed: {names}.' if names else 'Nothing to install.'
            if plan.skipped:
                text += ' Left alone: ' + ', '.join(
                    f'{name} ({why})' for name, why in plan.skipped) + '.'
            self.progressLabel.setText(text)

        self._run(work, done)

    def _installFromFiles(self) -> None:
        paths, _filter = QtWidgets.QFileDialog.getOpenFileNames(
            self, 'Install wheel files', '', 'Wheel files (*.whl)')
        if not paths:
            return
        names = ', '.join(os.path.basename(path) for path in paths)
        if not self._confirm(
                'Install from file',
                f'Install {names}?\n\nPackages they need are not fetched. A package '
                f'runs with full access to this computer. Install only what you trust.'):
            return

        def work(report):
            installed = []
            for path in paths:
                report(f'Installing {os.path.basename(path)}…')
                installed.append(packagestore.installWheel(
                    path, self._folder,
                    origin={'source': 'file', 'sha256': packagestore.fileSha256(path)}))
            return installed

        self._run(work, lambda installed: self.progressLabel.setText(
            'Installed: ' + ', '.join(f'{item.name} {item.version}' for item in installed) + '.'))

    def _checkForUpdates(self) -> None:
        names = [installed.name for installed in packagestore.installedDistributions(self._folder)
                 if installed.origin.get('source') != 'shipped'
                 and catalog.shippedWheel(installed.name, self._shippedFolder) is None]

        def work(report):
            newest, unknown = {}, []
            for name in names:
                report(f'Asking PyPI about {name}…')
                try:
                    newest[packagestore.normalizeName(name)] = packagestore.newestOnPyPI(name)
                except packagestore.StoreError:
                    unknown.append(name)  # not on PyPI: a vendor's file
            return newest, unknown

        def done(result):
            newest, unknown = result
            self._newest = newest
            self.refresh()
            text = f'Checked {len(newest)} package(s) on PyPI.'
            if unknown:
                text += ' Not on PyPI: ' + ', '.join(unknown) + '.'
            self.progressLabel.setText(text)

        if not names:
            self.progressLabel.setText('No installed package to check on PyPI.')
            return
        self._run(work, done, changes=False)

    def _openFolder(self) -> None:
        os.makedirs(self._folder, exist_ok=True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self._folder))

    def _restartNow(self) -> None:
        if not callable(self._restart) or self.busy():
            return
        if not self._confirm('Restart ImSwitch2',
                             'ImSwitch2 will shut down its hardware and start again. Continue?'):
            return
        self.close()
        self._restart()

    def closeEvent(self, event):
        if self.busy():
            QtWidgets.QMessageBox.information(
                self, 'Device packages', 'A package is being installed; wait for it to finish.')
            event.ignore()
            return
        super().closeEvent(event)
