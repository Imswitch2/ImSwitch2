"""Camera frame presets live in a register on this computer
(``config/camera_roi_presets.json``), not in the setup: saving one leaves
the setup, its hash and a shipped demo as they were. A setup's own presets
are still offered under their names."""
import json
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.model import roi_presets
from imswitch.imcontrol.model.roi_presets import FORMAT, RoiPresetStore


def _register(path, presets, **header):
    document = {'format': FORMAT, 'version': 1, 'presets': presets, **header}
    path.write_text(json.dumps(document), encoding='utf-8')
    return str(path)


def test_the_register_and_the_setups_presets_are_offered_together_the_register_first(tmp_path):
    path = _register(tmp_path / 'p.json', {
        'Imaging': {'x': 0, 'y': 0, 'w': 512, 'h': 512, 'detectors': ['Camera1']},
        'Shared': {'x': 8, 'y': 8, 'w': 64, 'h': 64}})
    setup = {'Shared': SimpleNamespace(x=0, y=0, w=1, h=1), 'Legacy': {'x': 4, 'y': 4, 'w': 32, 'h': 32}}
    store = RoiPresetStore.load(setup, path=path)
    assert sorted(store.all()) == ['Imaging', 'Legacy', 'Shared']
    assert store.get('Shared').w == 64 and store.get('Shared').source == 'register'
    assert store.get('Legacy').source == 'setup'
    assert 'Legacy' in store and 'Missing' not in store


def test_a_camera_is_offered_the_presets_for_it_that_fit_its_chip(tmp_path):
    path = _register(tmp_path / 'p.json', {
        'Big': {'x': 0, 'y': 0, 'w': 2048, 'h': 2048},
        'Mine': {'x': 0, 'y': 0, 'w': 256, 'h': 256, 'detectors': ['Camera1']},
        'Any': {'x': 100, 'y': 100, 'w': 256, 'h': 256}})
    store = RoiPresetStore.load({}, path=path)
    assert store.namesFor('Camera1', (2048, 2048)) == ['Any', 'Big', 'Mine']
    assert store.namesFor('Camera2', (2048, 2048)) == ['Any', 'Big']
    assert store.namesFor('Focus', (512, 512)) == ['Any']
    assert store.namesFor('Focus', None) == ['Any', 'Big']          # chip unknown


def test_built_in_names_bad_entries_and_a_newer_register_are_skipped_and_said(tmp_path):
    warnings = []
    log = SimpleNamespace(warning=warnings.append)
    path = _register(tmp_path / 'p.json', {
        'Full chip': {'x': 0, 'y': 0, 'w': 1, 'h': 1},
        'Half': {'x': 0, 'y': 0, 'w': 1.5, 'h': 1}})
    store = RoiPresetStore.load({'Custom': {'x': 0, 'y': 0, 'w': 1, 'h': 1},
                                 'Wrong': {'x': 'a', 'y': 0, 'w': 1, 'h': 1}},
                                path=path, logger=log)
    assert store.all() == {}
    assert len(warnings) == 4 and all('is not offered' in w for w in warnings)
    newer = _register(tmp_path / 'n.json', {'A': {'x': 0, 'y': 0, 'w': 1, 'h': 1}}, version=2)
    assert RoiPresetStore.load({}, path=newer).all() == {}
    (tmp_path / 'broken.json').write_text('{', encoding='utf-8')
    assert RoiPresetStore.load({}, path=str(tmp_path / 'broken.json')).all() == {}


def test_saving_writes_the_register_whole_and_removing_says_where_it_was(tmp_path):
    path = str(tmp_path / 'config' / 'camera_roi_presets.json')
    setup = {'Legacy': {'x': 4, 'y': 4, 'w': 32, 'h': 32}}
    store = RoiPresetStore.load(setup, path=path)
    store.save(' Imaging ', 0, 0, 512, 512, detectors=['Camera1'])
    document = json.loads(open(path, encoding='utf-8').read())
    assert document['format'] == FORMAT and document['version'] == 1
    assert document['presets'] == {'Imaging': {'x': 0, 'y': 0, 'w': 512, 'h': 512,
                                               'detectors': ['Camera1']}}
    assert RoiPresetStore.load({}, path=path).get('Imaging').detectors == ('Camera1',)
    assert store.remove('Imaging') == (True, False)
    assert json.loads(open(path, encoding='utf-8').read())['presets'] == {}
    assert store.remove('Legacy') == (False, True)       # the caller removes it from the setup
    for name in ('Full chip', 'Custom', '  '):
        with pytest.raises(ValueError):
            store.save(name, 0, 0, 1, 1)


def test_the_setups_presets_are_read_as_they_are_now():
    setup = SimpleNamespace(rois={})
    store = RoiPresetStore.load(setup, path='')
    setup.rois['Main'] = SimpleNamespace(x=1, y=2, w=3, h=4)
    assert store.get('Main').h == 4
    setup.rois = {}
    assert store.get('Main') is None


# -- ImControl's Image frame ------------------------------------------------------

@pytest.fixture
def frames(qapp, tmp_path, monkeypatch):
    from .test_settings_component_state import FakeDetector, makeController
    path = _register(tmp_path / 'presets.json', {
        'Wide': {'x': 0, 'y': 0, 'w': 1024, 'h': 1024}})
    monkeypatch.setattr(roi_presets, 'presetsFilePath', lambda: path)
    saved = []
    from imswitch.imcontrol.model import configfiletools
    monkeypatch.setattr(configfiletools, 'saveSetupInfo',
                        lambda *a, **k: saved.append(k.get('sections')))
    monkeypatch.setattr(configfiletools, 'loadOptions', lambda: (None, False))
    camera = FakeDetector('Camera1')
    small = FakeDetector('Small', fullShape=(512, 512))
    controller = makeController([camera, small])
    controller._setupInfo.rois = {'Legacy': SimpleNamespace(x=0, y=0, w=64, h=64)}
    controller._setupInfo.removeROI = lambda name: controller._setupInfo.rois.pop(name, None)
    controller._refreshFrameModeLists()
    return controller, path, saved


def _modes(controller, name):
    return controller.allParams[name].frameMode.opts['limits']


def test_image_frame_offers_each_camera_the_presets_that_fit_it(frames):
    controller, _, _ = frames
    assert _modes(controller, 'Camera1') == ['Full chip', 'Legacy', 'Wide', 'Custom']
    assert _modes(controller, 'Small') == ['Full chip', 'Legacy', 'Custom']


def test_adding_a_frame_mode_writes_the_register_for_that_camera_not_the_setup(frames, monkeypatch):
    controller, path, saved = frames
    from imswitch.imcontrol.view import guitools
    monkeypatch.setattr(guitools, 'askForTextInput', lambda *a, **k: 'Imaging')
    controller.saveMode()
    presets = json.loads(open(path, encoding='utf-8').read())['presets']
    assert presets['Imaging']['detectors'] == ['Camera1'] and 'Wide' in presets
    assert saved == [] and 'Imaging' not in controller._setupInfo.rois
    assert 'Imaging' in _modes(controller, 'Camera1')
    assert 'Imaging' not in _modes(controller, 'Small')
    assert _modes(controller, 'Camera1')[-1] == 'Custom'


def test_a_built_in_name_is_refused(frames, monkeypatch):
    controller, path, saved = frames
    from imswitch.imcontrol.view import guitools
    shown = []
    monkeypatch.setattr(guitools, 'askForTextInput', lambda *a, **k: 'Full chip')
    monkeypatch.setattr(guitools, 'showWarning', lambda *a, **k: shown.append(a[2]))
    controller.saveMode()
    assert shown and 'built-in' in shown[0]
    assert set(json.loads(open(path, encoding='utf-8').read())['presets']) == {'Wide'}


def test_deleting_removes_a_register_preset_there_and_a_setup_one_from_the_setup(frames, monkeypatch):
    controller, path, saved = frames
    from imswitch.imcontrol.view import guitools
    monkeypatch.setattr(guitools, 'askYesNoQuestion', lambda *a, **k: True)
    params = controller.getCurrentParams()
    params.frameMode.setValue('Wide')
    controller.deleteMode()
    assert json.loads(open(path, encoding='utf-8').read())['presets'] == {} and saved == []
    params.frameMode.setValue('Legacy')
    controller.deleteMode()
    assert 'Legacy' not in controller._setupInfo.rois and saved == [['rois']]
    params.frameMode.setValue('Full chip')
    controller.deleteMode()                     # a built-in mode is no preset
    assert 'Full chip' in _modes(controller, 'Camera1')


def test_a_register_that_cannot_be_read_is_never_replaced(tmp_path):
    for text in ('{"format": "imswitch-camera-roi-presets", "version": 2, "presets": {"A": {}}}',
                 '{"format": "imswitch-camera-roi-presets", "version": "x", "presets": {}}',
                 '{"presets": {"A": {"x": 0,}}}'):
        path = tmp_path / 'p.json'
        path.write_text(text, encoding='utf-8')
        store = RoiPresetStore.load({}, path=str(path))
        assert store.readError and store.all() == {}
        with pytest.raises(RuntimeError, match='not changed'):
            store.save('C', 0, 0, 1, 1)
        assert path.read_text(encoding='utf-8') == text


def test_an_entry_of_the_wrong_shape_is_skipped_not_fatal(tmp_path):
    path = _register(tmp_path / 'p.json', {'List': [0, 0, 4, 4], ' Ok ': {'x': 0, 'y': 0, 'w': 4, 'h': 4}})
    store = RoiPresetStore.load({}, path=path)
    assert list(store.all()) == ['Ok'] and 'List' in store.skipped


def test_saving_keeps_what_another_imswitch_saved_meanwhile(tmp_path):
    path = _register(tmp_path / 'p.json', {})
    mine = RoiPresetStore.load({}, path=path)
    theirs = RoiPresetStore.load({}, path=path)
    theirs.save('Theirs', 0, 0, 8, 8)
    mine.save('Mine', 0, 0, 4, 4)
    assert set(json.loads(open(path, encoding='utf-8').read())['presets']) == {'Mine', 'Theirs'}
    theirs.remove('Theirs')
    mine.remove('Mine')
    assert json.loads(open(path, encoding='utf-8').read())['presets'] == {}


def test_a_cameras_own_preset_wins_and_others_keep_the_setups(tmp_path):
    path = _register(tmp_path / 'p.json', {'X': {'x': 0, 'y': 0, 'w': 8, 'h': 8,
                                                 'detectors': ['Camera1']}})
    store = RoiPresetStore.load({'X': {'x': 4, 'y': 4, 'w': 16, 'h': 16}}, path=path)
    assert store.getFor('X', 'Camera1').w == 8
    assert store.getFor('X', 'Camera2').w == 16
    assert store.namesFor('Camera2') == ['X']
    assert store.getFor('X', 'Small', (10, 10)) is None


def test_overwriting_a_setup_preset_keeps_it_for_every_camera(frames, monkeypatch):
    controller, path, saved = frames
    from imswitch.imcontrol.view import guitools
    monkeypatch.setattr(guitools, 'askForTextInput', lambda *a, **k: 'Legacy')
    monkeypatch.setattr(guitools, 'askYesNoQuestion', lambda *a, **k: True)
    controller.saveMode()
    preset = json.loads(open(path, encoding='utf-8').read())['presets']['Legacy']
    assert 'detectors' not in preset and saved == []
    assert 'Legacy' in _modes(controller, 'Small')


def test_deleting_a_register_preset_offers_the_setups_again_and_leaves_the_setup(frames, monkeypatch):
    controller, path, saved = frames
    from imswitch.imcontrol.view import guitools
    store = controller._roiPresets
    store.save('Legacy', 0, 0, 32, 32, detectors=['Camera1'])
    asked = []
    monkeypatch.setattr(guitools, 'askYesNoQuestion', lambda *a, **k: asked.append(a[2]) or True)
    controller._refreshFrameModeLists()
    controller.getCurrentParams().frameMode.setValue('Legacy')
    controller.deleteMode()
    assert 'offered again' in asked[0] and saved == []
    assert 'Legacy' in controller._setupInfo.rois and store.getFor('Legacy', 'Camera1').w == 64


def test_a_mode_this_camera_is_not_offered_shows_as_custom(frames):
    controller, _, _ = frames
    params = controller.allParams['Small']
    with controller._writebackSuppressed():
        controller._showFrameMode(params, 'Wide')
    assert params.frameMode.value() == 'Custom'
    choices = {item.id: item.editor.get('choices') for item in controller.getSetupModeStateItems()
               if item.id.endswith('/roi')}
    assert [c['value'] for c in choices['detector/Small/roi']] == ['Full chip', 'Legacy']
    assert [c['value'] for c in choices['detector/Camera1/roi']] == ['Full chip', 'Legacy', 'Wide']
