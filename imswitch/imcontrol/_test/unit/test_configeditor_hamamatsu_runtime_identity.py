"""Import cached physical identity via the normal Config Studio transaction."""
import json

import pytest

pytest.importorskip('PyQt5')

from imswitch.imcontrol.model.devices.camera_identity import CameraIdentity
from imswitch.imcontrol.view.configeditor import editor


def _window(tmp_path, monkeypatch, *, hosted=True, selectors=None):
    setup_dir = tmp_path / 'imcontrol_setups'
    setup_dir.mkdir()
    running = setup_dir / 'running.json'
    other = setup_dir / 'other.json'
    data = {'detectors': {'Green': {
        'managerName': 'HamamatsuManager', 'forAcquisition': True,
        'managerProperties': {'cameraListIndex': 0, 'hamamatsu': {},
                              'cameraPixelSizeUm': .15, **(selectors or {})},
    }}, 'availableWidgets': []}
    for path in (running, other):
        path.write_text(json.dumps(data), encoding='utf-8')
    config = tmp_path / 'config'
    config.mkdir()
    (config / 'imcontrol_options.json').write_text(
        json.dumps({'setupFileName': running.name}), encoding='utf-8')
    monkeypatch.setattr(editor.MainWindow, '_OPTIONS_SEARCH_ROOTS', [config])
    monkeypatch.setattr(editor, '_default_setup_dir', lambda: setup_dir)
    monkeypatch.setattr(editor, '_user_template_dir', lambda: tmp_path / 'templates')
    identities = {'Green': CameraIdentity.from_dcam(1, 'C13440-20CU', 'S/N: 001234')}
    options = (dict(runtime_setup_path=running, runtime_identity_provider=identities.get)
               if hosted else {})
    window = editor.MainWindow(start_folder=str(setup_dir), **options)
    window._on_device_selected('detectors', 'Green')
    return window, running, other, identities


def _field(window, key):
    return window._editor._field_widgets[('props', key)]


def test_import_is_staged_then_applied_and_saved(qapp, tmp_path, monkeypatch):
    window, running, _, _ = _window(tmp_path, monkeypatch)
    form = window._editor
    assert not form._identity_panel.isHidden()
    assert form._identity_import_btn.isEnabled()
    pixel = _field(window, 'cameraPixelSizeUm')
    pixel._w.setText('0.123')
    pixel._w.textEdited.emit('0.123')
    form._identity_import_btn.click()
    assert _field(window, 'cameraSerialNumber').get_value() == '001234'
    assert _field(window, 'cameraModel').get_value() == 'C13440-20CU'
    assert _field(window, 'cameraListIndex').get_value() == 0
    assert not form._identity_import_btn.isEnabled()
    assert 'cameraSerialNumber' not in window._data['detectors']['Green']['managerProperties']
    assert 'cameraSerialNumber' not in running.read_text()
    form._do_apply()
    assert window._modified
    assert 'cameraSerialNumber' not in running.read_text()
    window._save_file()
    props = json.loads(running.read_text())['detectors']['Green']['managerProperties']
    assert props['cameraSerialNumber'] == '001234'
    assert props['cameraModel'] == 'C13440-20CU'
    assert props['cameraListIndex'] == 0
    assert props['cameraPixelSizeUm'] == .123
    assert str(running.resolve()) in window.saved_files()


def test_other_config_and_comparison_pane_are_not_confused(qapp, tmp_path, monkeypatch):
    window, running, other, _ = _window(tmp_path, monkeypatch)
    window._enter_compare_mode()
    window._on_device_selected('detectors', 'Green', 'compare')
    assert window._editor._identity_panel.isHidden()
    window._on_device_selected('detectors', 'Green', 'primary')
    assert not window._editor._identity_panel.isHidden()
    assert window._leave_compare_mode()
    window._load_file(str(other))
    window._on_device_selected('detectors', 'Green')
    assert window._editor._identity_panel.isHidden()
    window._load_file(str(running))
    window._on_device_selected('detectors', 'Green')
    assert not window._editor._identity_panel.isHidden()


def test_standalone_has_no_import_action(qapp, tmp_path, monkeypatch):
    window, _, _, _ = _window(tmp_path, monkeypatch, hosted=False)
    assert window._editor._identity_panel is None


def test_overwrite_confirmation_and_disconnected_camera(qapp, tmp_path, monkeypatch):
    window, _, _, identities = _window(tmp_path, monkeypatch, selectors={
        'cameraModel': 'wrong', 'cameraSerialNumber': 1234,
    })
    form = window._editor
    monkeypatch.setattr(editor.QMessageBox, 'question', lambda *a, **k: editor.QMessageBox.No)
    form._identity_import_btn.click()
    assert _field(window, 'cameraSerialNumber').get_value() == 1234
    monkeypatch.setattr(editor.QMessageBox, 'question', lambda *a, **k: editor.QMessageBox.Yes)
    form._identity_import_btn.click()
    assert _field(window, 'cameraSerialNumber').get_value() == '001234'
    identities.clear()
    form._refresh_detected_identity()
    assert form._identity_panel.isHidden()
    assert not form._identity_import_btn.isEnabled()


def test_stale_identity_is_not_imported_after_confirmation(qapp, tmp_path, monkeypatch):
    window, _, _, identities = _window(tmp_path, monkeypatch, selectors={'cameraModel': 'wrong'})
    def disconnect(*args, **kwargs):
        identities.clear()
        return editor.QMessageBox.Yes
    monkeypatch.setattr(editor.QMessageBox, 'question', disconnect)
    window._editor._identity_import_btn.click()
    assert _field(window, 'cameraModel').get_value() == 'wrong'
    assert not _field(window, 'cameraSerialNumber').is_touched()


def test_reusing_renamed_device_name_does_not_import_old_identity(qapp, tmp_path, monkeypatch):
    window, _, _, _ = _window(tmp_path, monkeypatch)
    original = window._data['detectors']['Green']
    window._on_device_rename('detectors', 'Green', 'Renamed')
    window._add_device('detectors', 'Green', original.copy())
    window._on_device_selected('detectors', 'Green')
    assert window._editor._identity_panel.isHidden()
