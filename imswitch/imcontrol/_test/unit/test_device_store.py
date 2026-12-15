"""The device store of ImControl: its catalog and its dialog."""

import ast
import os
import sys

import pytest
from qtpy import QtWidgets

from imswitch.imcommon._test.test_package_store import makeWheel
from imswitch.imcommon.model import packagestore
from imswitch.imcontrol.model.plugins import store_catalog as catalog

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', '..'))
_SPEC = os.path.join(_REPO_ROOT, 'imswitch.spec')


def _specList(name):
    with open(_SPEC, encoding='utf-8') as file:
        tree = ast.parse(file.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and node.targets[0].id == name:
            return ast.literal_eval(node.value)
    raise AssertionError(name)


@pytest.fixture
def folders(tmp_path):
    packages = tmp_path / 'python_packages'
    shipped = tmp_path / 'device_plugins'
    shipped.mkdir()
    return str(packages), shipped


THORLABS = catalog.entryById('imswitch-device-thorlabs')


# --- catalog -----------------------------------------------------------------


@pytest.mark.skipif(not os.path.isfile(_SPEC), reason='needs a source checkout')
def test_the_installer_ships_a_wheel_of_every_plugin_the_catalog_says_it_ships():
    shipped = sorted(entry.shipped for entry in catalog.CATALOG if entry.shipped)
    assert shipped == sorted(_specList('STORE_DEVICE_PLUGINS'))
    for name in shipped:
        assert os.path.isfile(os.path.join(_REPO_ROOT, 'examples', 'plugins', name,
                                           'pyproject.toml')), name
    # What the bundle already contains is not offered a second time.
    bundled = {distribution for distribution, _package in _specList('BUNDLED_DEVICE_PLUGINS')}
    assert not bundled & set(shipped)


@pytest.mark.skipif(not os.path.isfile(_SPEC), reason='needs a source checkout')
def test_a_plugin_that_takes_over_built_in_manager_names_says_so_before_installing():
    import json

    for entry in catalog.CATALOG:
        if not entry.shipped:
            continue
        package = entry.shipped.replace('-', '_')
        with open(os.path.join(_REPO_ROOT, 'examples', 'plugins', entry.shipped, 'src',
                               package, 'imswitch.json'), encoding='utf-8') as file:
            managers = json.load(file)['contributions']['device_managers']
        assert sorted(entry.managers) == sorted(manager['id'] for manager in managers)
        builtInNames = [alias for manager in managers
                        for alias in manager.get('manager_name_aliases', [])
                        if alias.endswith('Manager') and os.path.isfile(os.path.join(
                            _REPO_ROOT, 'imswitch', 'imcontrol', 'model', 'managers',
                            manager['kind'] + 's', alias + '.py'))]
        for alias in builtInNames:
            assert entry.notice and alias in entry.notice, (entry.id, alias)


def test_catalog_entries_are_well_formed():
    ids = [entry.id for entry in catalog.CATALOG]
    assert len(ids) == len(set(ids))
    for entry in catalog.CATALOG:
        assert entry.primary, entry.id
        assert entry.description and entry.name
        assert catalog.entryForDistribution(entry.primary) is entry
    ic4 = catalog.entryById('imagingcontrol4')
    assert 'proprietary' in ic4.notice and 'GenTL' in ic4.also_needed


def test_a_shipped_plugin_goes_from_not_installed_to_installed_to_stale(folders):
    packages, shipped = folders
    assert catalog.statusOf(THORLABS, packages, shippedFolder=str(shipped)).state == (
        catalog.UNAVAILABLE)  # a pip install ships no wheel

    makeWheel(shipped, 'imswitch-device-thorlabs', '0.2.0')
    status = catalog.statusOf(THORLABS, packages, shippedFolder=str(shipped))
    assert (status.state, status.availableVersion) == (catalog.NOT_INSTALLED, '0.2.0')

    steps = []
    plain = catalog.CatalogEntry('x', 'x', 'x', shipped='imswitch-device-thorlabs')
    installed = catalog.installEntry(plain, packages, shippedFolder=str(shipped),
                                     report=steps.append)
    assert [item.name for item in installed] == ['imswitch-device-thorlabs']
    assert installed[0].origin['source'] == 'shipped'
    assert catalog.statusOf(THORLABS, packages, shippedFolder=str(shipped)).state == (
        catalog.INSTALLED)

    # ImSwitch2 is updated and brings a changed plugin under the same version
    # number, as the example plugins do: the installed copy is stale.
    makeWheel(shipped, 'imswitch-device-thorlabs', '0.2.0', {
        'imswitch_device_thorlabs/__init__.py': 'fixed = True\n'})
    status = catalog.statusOf(THORLABS, packages, shippedFolder=str(shipped))
    assert status.state == catalog.UPDATE_AVAILABLE
    assert 'differs' in status.detail

    catalog.installEntry(plain, packages, shippedFolder=str(shipped))
    assert catalog.statusOf(THORLABS, packages, shippedFolder=str(shipped)).state == (
        catalog.INSTALLED)
    assert [item.name for item in catalog.uninstallEntry(THORLABS, packages)] == [
        'imswitch-device-thorlabs']
    assert packagestore.installedDistributions(packages) == []


def test_a_copy_installed_by_hand_shows_as_stale(folders):
    # The rig's case: the plugin was put there with pip --target months ago.
    packages, shipped = folders
    makeWheel(shipped, 'imswitch-device-thorlabs', '0.2.0')
    byHand = makeWheel(shipped.parent, 'imswitch-device-thorlabs', '0.2.0', {
        'imswitch_device_thorlabs/__init__.py': 'old = True\n'})
    packagestore.installWheel(byHand, packages)

    assert catalog.statusOf(THORLABS, packages, shippedFolder=str(shipped)).state == (
        catalog.UPDATE_AVAILABLE)


def test_a_pypi_package_shows_an_update_once_someone_looked(folders, wheels=None):
    packages, shipped = folders
    entry = catalog.entryById('imagingcontrol4')
    if not entry.supportsThisPlatform():
        pytest.skip('not offered on this platform')
    packagestore.installWheel(makeWheel(shipped, 'imagingcontrol4', '1.5.0'), packages)

    assert catalog.statusOf(entry, packages).state == catalog.INSTALLED
    status = catalog.statusOf(entry, packages, newestVersions={'imagingcontrol4': '1.6.0'})
    assert (status.state, status.installedVersion, status.availableVersion) == (
        catalog.UPDATE_AVAILABLE, '1.5.0', '1.6.0')
    assert catalog.statusOf(
        entry, packages, newestVersions={'imagingcontrol4': '1.5.0'}).state == catalog.INSTALLED


# --- dialog ------------------------------------------------------------------


@pytest.fixture
def answers(monkeypatch):
    """Answer every question box with Yes and record what was shown."""
    shown = []

    def question(parent, title, text, *args, **kwargs):
        shown.append(('question', title, text))
        return QtWidgets.QMessageBox.Yes

    def note(kind):
        def show(parent, title, text, *args, **kwargs):
            shown.append((kind, title, text))
            return QtWidgets.QMessageBox.Ok
        return show

    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', question)
    monkeypatch.setattr(QtWidgets.QMessageBox, 'warning', note('warning'))
    monkeypatch.setattr(QtWidgets.QMessageBox, 'information', note('information'))
    return shown


def _dialog(qtbot, folders, **kwargs):
    from imswitch.imcontrol.view.DeviceStoreDialog import DeviceStoreDialog

    packages, shipped = folders
    dialog = DeviceStoreDialog(folder=packages, shippedFolder=str(shipped),
                               **dict({'enabled': True}, **kwargs))
    qtbot.addWidget(dialog)
    return dialog


def _row(dialog, text):
    for row in range(dialog.table.rowCount()):
        if text in dialog.table.item(row, 0).text():
            return row
    raise AssertionError(f'no row for {text}')


def _buttons(dialog, row):
    cell = dialog.table.cellWidget(row, 3)
    return {button.text(): button for button in cell.findChildren(QtWidgets.QPushButton)}


def test_the_dialog_installs_a_shipped_plugin_and_asks_for_a_restart(qtbot, folders, answers):
    packages, shipped = folders
    makeWheel(shipped, 'imswitch-device-thorlabs', '0.2.0')
    restarted = []
    dialog = _dialog(qtbot, folders, restart=lambda: restarted.append(True))
    row = _row(dialog, 'Thorlabs device plugin')
    assert dialog.table.item(row, 2).text() == 'Not installed'
    assert not dialog.restartBanner.isVisibleTo(dialog)

    _buttons(dialog, row)['Install'].click()
    qtbot.waitUntil(lambda: not dialog.busy(), timeout=10000)

    # Asked first, with what installing this plugin changes on the rig.
    kind, _title, text = answers[0]
    assert kind == 'question' and 'KinesisStageManager' in text
    assert [item.name for item in packagestore.installedDistributions(packages)] == [
        'imswitch-device-thorlabs']
    row = _row(dialog, 'Thorlabs device plugin')
    assert dialog.table.item(row, 2).text() == 'Installed (0.2.0)'
    assert set(_buttons(dialog, row)) == {'Remove'}
    assert dialog.restartBanner.isVisibleTo(dialog)
    # What ImSwitch2 cannot install is said once it is done.
    assert any(kind == 'information' and 'Kinesis' in text for kind, _t, text in answers)

    dialog.restartButton.click()
    assert restarted == [True]


def test_declining_the_question_installs_nothing(qtbot, folders, monkeypatch):
    packages, shipped = folders
    makeWheel(shipped, 'imswitch-device-thorlabs', '0.2.0')
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question',
                        lambda *args, **kwargs: QtWidgets.QMessageBox.No)
    dialog = _dialog(qtbot, folders)

    _buttons(dialog, _row(dialog, 'Thorlabs device plugin'))['Install'].click()

    assert not dialog.busy()
    assert packagestore.installedDistributions(packages) == []


def test_packages_put_there_by_hand_are_listed_and_can_be_removed(qtbot, folders, answers):
    packages, shipped = folders
    packagestore.installWheel(makeWheel(shipped.parent, 'vendor-sdk', '3.1'), packages)
    dialog = _dialog(qtbot, folders)
    row = _row(dialog, 'vendor-sdk')
    assert dialog.table.item(row, 2).text() == 'Installed (3.1)'

    _buttons(dialog, row)['Remove'].click()
    qtbot.waitUntil(lambda: not dialog.busy(), timeout=10000)

    assert packagestore.installedDistributions(packages) == []
    assert dialog.restartBanner.isVisibleTo(dialog)


def test_a_failure_is_shown_and_leaves_the_dialog_usable(qtbot, folders, answers, monkeypatch):
    packages, shipped = folders
    makeWheel(shipped, 'imswitch-device-thorlabs', '0.2.0')
    dialog = _dialog(qtbot, folders)

    def fail(*args, **kwargs):
        raise packagestore.StoreError('the wheel is damaged')

    monkeypatch.setattr(catalog, 'installEntry', fail)
    _buttons(dialog, _row(dialog, 'Thorlabs device plugin'))['Install'].click()
    qtbot.waitUntil(lambda: not dialog.busy(), timeout=10000)

    assert ('warning', 'Device packages', 'the wheel is damaged') in answers
    assert not dialog.restartBanner.isVisibleTo(dialog)
    assert _buttons(dialog, _row(dialog, 'Thorlabs device plugin'))['Install'].isEnabled()


def test_a_pip_installation_is_told_to_use_pip_and_can_install_nothing(qtbot, folders):
    _packages, shipped = folders
    makeWheel(shipped, 'imswitch-device-thorlabs', '0.2.0')
    dialog = _dialog(qtbot, folders, enabled=False)

    assert 'pip install' in dialog.introLabel.text()
    assert not _buttons(dialog, _row(dialog, 'Thorlabs device plugin'))['Install'].isEnabled()
    assert not dialog.pypiButton.isEnabled() and not dialog.fileButton.isEnabled()


def test_enabled_follows_whether_this_is_a_standalone_bundle(qtbot, folders, monkeypatch):
    from imswitch.imcontrol.view.DeviceStoreDialog import DeviceStoreDialog

    packages, shipped = folders
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    dialog = DeviceStoreDialog(folder=packages, shippedFolder=str(shipped))
    qtbot.addWidget(dialog)
    assert dialog.pypiButton.isEnabled()


def test_the_window_for_a_setup_that_failed_to_load_offers_the_store(qtbot, monkeypatch):
    # A setup naming a plugin that is not installed ends in that window.
    from imswitch.imcontrol.view import DeviceStoreDialog as module
    from imswitch.imcontrol.view.ImControlLoadErrorView import ImControlLoadErrorView

    view = ImControlLoadErrorView(RuntimeError('Could not resolve detector manager'))
    qtbot.addWidget(view)
    opened = []
    monkeypatch.setattr(module.DeviceStoreDialog, 'show', lambda self: opened.append(self))
    assert view.deviceStoreAction.text() == 'Install device packages…'

    view.deviceStoreAction.trigger()
    view.deviceStoreAction.trigger()

    assert len(opened) == 2 and opened[0] is opened[1]  # one dialog, shown again
