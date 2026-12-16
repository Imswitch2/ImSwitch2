import pytest

from imswitch.imcontrol.model import configfiletools, setupfolder
from imswitch.imcontrol.model.Options import Options
from imswitch.imcontrol.model.SetupInfo import SetupInfo as ViewSetupInfo


def _useDefaultSetupFolder(monkeypatch, folder):
    monkeypatch.setattr(setupfolder, 'defaultSetupFolder', lambda: str(folder))


def test_setup_list_is_sorted(tmp_path, monkeypatch):
    monkeypatch.setattr(configfiletools, '_options',
                        Options(setupFileName='', setupFolder=str(tmp_path)))
    for name in ('z_scope.json', 'a_scope.json', 'm_scope.json'):
        (tmp_path / name).write_text('{}')

    assert configfiletools.getSetupList() == [
        'a_scope.json',
        'm_scope.json',
        'z_scope.json',
    ]


def test_first_run_prefers_no_hardware_setup(tmp_path, monkeypatch):
    setup_dir = tmp_path / 'setups'
    setup_dir.mkdir()
    for name in ('example_coolLED.json', 'example_no_hardware.json', 'other.json'):
        (setup_dir / name).write_text('{}')

    _useDefaultSetupFolder(monkeypatch, setup_dir)
    monkeypatch.setattr(configfiletools, '_optionsFilePath', str(tmp_path / 'options.json'))
    monkeypatch.setattr(configfiletools, '_options', None)

    options, did_not_exist = configfiletools.loadOptions()

    assert did_not_exist is True
    assert options.setupFileName == 'example_no_hardware.json'


def test_first_run_falls_back_to_first_sorted_setup(tmp_path, monkeypatch):
    setup_dir = tmp_path / 'setups'
    setup_dir.mkdir()
    for name in ('z_scope.json', 'a_scope.json'):
        (setup_dir / name).write_text('{}')

    _useDefaultSetupFolder(monkeypatch, setup_dir)
    monkeypatch.setattr(configfiletools, '_optionsFilePath', str(tmp_path / 'options.json'))
    monkeypatch.setattr(configfiletools, '_options', None)

    options, _ = configfiletools.loadOptions()

    assert options.setupFileName == 'a_scope.json'


def test_imcontrol_load_error_view_exposes_hardware_recovery(qtbot):
    pytest.importorskip('PyQt5')
    from qtpy import QtCore, QtWidgets
    from imswitch.imcontrol.view.ImControlLoadErrorView import ImControlLoadErrorView

    view = ImControlLoadErrorView(RuntimeError('camera failed'))
    qtbot.addWidget(view)

    menus = view.menuBar().findChildren(
        QtWidgets.QMenu,
        None,
        QtCore.Qt.FindDirectChildrenOnly,
    )
    hardware = next(menu for menu in menus if menu.title() == '&Hardware')

    assert [action.text() for action in hardware.actions()] == [
        'Pick hardware setup…',
        'Edit hardware configuration…',
        'Install device packages…',
    ]
    assert 'Hardware Control could not start' in view.recoveryHeaderLabel.text()
    assert 'choose another setup' in view.recoveryHelpLabel.text()
    assert view.pickSetupButton.text() == 'Pick hardware setup…'
    assert view.configEditorButton.text() == 'Edit hardware configuration…'
    assert 'Startup error details' in view.errorHeaderLabel.text()
    assert 'RuntimeError: camera failed' in view.errorMessage.toPlainText()


class _StopStartup(Exception):
    pass


@pytest.mark.parametrize('confirmed', [True, False])
def test_a_missing_setup_opens_the_picker_with_the_same_named_file_suggested(
        qtbot, tmp_path, monkeypatch, confirmed):
    """A setup the options name that is gone is not silently replaced by a
    same-named file in a subfolder: the picker says why it opened, suggests
    that file by its name in the list, and the options name it only once the
    user confirms."""
    import json

    from qtpy import QtWidgets

    import imswitch.imcontrol as imcontrol
    from imswitch.imcontrol.view.PickSetupDialog import PickSetupDialog

    folder = tmp_path / 'setups'
    (folder / 'archive_2024').mkdir(parents=True)
    (folder / 'archive_2024' / 'rig.json').write_text('{}')
    (folder / 'other.json').write_text('{}')
    optionsPath = tmp_path / 'options.json'
    optionsPath.write_text(Options(setupFileName='rig.json', setupFolder=str(folder)).to_json())
    monkeypatch.setattr(configfiletools, '_optionsFilePath', str(optionsPath))
    monkeypatch.setattr(configfiletools, '_options', None)
    monkeypatch.setattr(configfiletools, '_setupForThisRun', None)

    shown = {}

    def exec_(dialog):
        qtbot.addWidget(dialog)
        shown['information'] = dialog.informationLabel.text()
        shown['setups'] = [dialog.setupPicker.itemText(i)
                           for i in range(dialog.setupPicker.count())]
        shown['selected'] = dialog.getSelectedSetup()
        shown['optionsWhileOpen'] = json.loads(optionsPath.read_text())['setupFileName']
        return QtWidgets.QDialog.Accepted if confirmed else QtWidgets.QDialog.Rejected

    monkeypatch.setattr(PickSetupDialog, "exec_", exec_)
    loadSetupInfo = configfiletools.loadSetupInfo
    loads = []

    def loadOnce(options, setupInfoType):
        loads.append(options.setupFileName)
        if len(loads) > 1:
            raise _StopStartup  # the picked setup is about to load: enough
        return loadSetupInfo(options, setupInfoType)

    monkeypatch.setattr(configfiletools, 'loadSetupInfo', loadOnce)

    with pytest.raises(_StopStartup if confirmed else SystemExit):
        imcontrol.getMainViewAndController(None)

    assert shown['information'].startswith(
        'The setup "rig.json" was not found; a file of the same name was found at '
        '"archive_2024/rig.json".')
    # The list names setups relative to the setup folder, posix style.
    assert shown['setups'] == ['other.json', 'archive_2024/rig.json']
    assert shown['selected'] == 'archive_2024/rig.json'
    assert shown['optionsWhileOpen'] == 'rig.json'
    saved = json.loads(optionsPath.read_text())['setupFileName']
    if confirmed:
        assert loads == ['rig.json', 'archive_2024/rig.json']
        assert saved == 'archive_2024/rig.json'
    else:
        assert saved == 'rig.json'


@pytest.mark.parametrize('text, expected', [
    ('{"detectors": {\n "cam": }', 'line 2'),
    ('[1, 2]', 'JSON object'),
])
def test_an_unreadable_setup_file_error_names_the_file(tmp_path, text, expected):
    """The start-up error page shows the exception text: a bare
    "Expecting value: line 1 column 1" does not say which file."""
    (tmp_path / 'rig.json').write_text(text, encoding='utf-8')
    options = Options(setupFileName='rig.json', setupFolder=str(tmp_path))
    with pytest.raises(ValueError) as error:
        configfiletools.loadSetupInfo(options, ViewSetupInfo)
    assert str(tmp_path / 'rig.json') in str(error.value)
    assert expected in str(error.value)
