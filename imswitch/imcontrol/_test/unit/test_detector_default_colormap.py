"""A detector's live layer starts in the colormap its setup entry names.

``colormap`` on a detector entry replaces the old rule that a detector called
"Red" got napari's "red". Without it a live layer is ``grayclip``.

The tests that need the real napari run it in a child process
(``python this_file.py <test name>``): test_no_hardware_ui_smoke replaces
``napari`` with a stand-in, and a real one imported earlier in the same
process breaks it.
"""
import ast
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("PyQt5")

from imswitch.imcommon.model import colormaps
from imswitch.imcontrol.model.SetupInfo import DetectorInfo
from imswitch.imcontrol.model.managers.DetectorsManager import DetectorsManager
from imswitch.imcontrol.view.configeditor import editor

KNOWN = {'gray', 'red', 'green', 'blue', 'cyan', 'magenta', 'yellow', 'hot', 'viridis', 'magma'}


class _Layers(list):
    pass


class _Viewer:
    """Stands in for napari: knows ``KNOWN`` and ``grayclip``, like the real one after registration."""

    def __init__(self):
        self.layers = _Layers()

    def add_image(self, data, name=None, colormap=None, **kwargs):
        if colormap not in KNOWN | {'grayclip'}:
            raise KeyError(colormap)
        layer = SimpleNamespace(name=name, colormap=SimpleNamespace(name=colormap),
                                protected=kwargs.get('protected'))
        self.layers.append(layer)
        return layer


class _Logger:
    def __init__(self):
        self.warnings = []

    def warning(self, message):
        self.warnings.append(message)


_APP = []


def _new_widget():
    """The shipping image widget on a model-only napari viewer (dev's layer
    manager makes the layers), with the layer manager's log captured."""
    from qtpy import QtWidgets
    _APP.append(QtWidgets.QApplication.instance() or QtWidgets.QApplication([]))
    from imswitch.imcontrol._test.unit._napari_model_viewer import HeadlessImageWidget
    from imswitch.imcontrol.view.widgets import _napari_live_layers

    widget = HeadlessImageWidget()
    widget._logger = _napari_live_layers._logger = _Logger()
    return widget


def _start(widget, names, colormaps=None):
    widget.setLiveViewLayers(names, colormaps)
    return {name: widget.imgLayers[name].colormap.name for name in names}


def _case_a_detector_named_like_a_colormap_is_grayclip_without_the_field():
    widget = _new_widget()
    assert _start(widget, ['Red', 'Green', 'Magenta', 'Cam']) == {
        'Red': 'grayclip', 'Green': 'grayclip', 'Magenta': 'grayclip', 'Cam': 'grayclip'}
    assert widget._logger.warnings == []


def _case_the_configured_colormap_is_used():
    widget = _new_widget()
    assert _start(widget, ['Red', 'Cam'], {'Red': 'hot', 'Cam': 'magenta'}) == {
        'Red': 'hot', 'Cam': 'magenta'}


def _case_an_empty_or_non_text_value_is_the_default():
    widget = _new_widget()
    assert _start(widget, ['A', 'B', 'C'], {'A': None, 'B': '', 'C': object()}) == {
        'A': 'grayclip', 'B': 'grayclip', 'C': 'grayclip'}
    assert widget._logger.warnings == []


def _case_an_unknown_colormap_warns_once_naming_detector_and_value_and_falls_back():
    widget = _new_widget()
    assert _start(widget, ['Cam', 'Other'], {'Cam': 'hott'}) == {'Cam': 'grayclip', 'Other': 'grayclip'}
    [message] = widget._logger.warnings
    assert 'Cam' in message and 'hott' in message


def _case_an_existing_layer_keeps_the_colormap_the_user_gave_it():
    widget = _new_widget()
    _start(widget, ['Cam'], {'Cam': 'hot'})
    widget.imgLayers['Cam'].colormap = 'viridis'  # changed in the viewer
    _start(widget, ['Cam'], {'Cam': 'hot'})
    assert widget.imgLayers['Cam'].colormap.name == 'viridis'


def _case_every_offered_colormap_resolves_in_the_imcontrol_viewer():
    from napari.utils.colormaps import ensure_colormap
    from imswitch.imcommon.view.guitools import naparitools

    naparitools.addNapariGrayclipColormap()
    for name in colormaps.COLORMAP_NAMES:
        assert ensure_colormap(name).name == name or name == 'grayclip'
    assert 'hot' in colormaps.COLORMAP_NAMES and 'grayclip' in colormaps.COLORMAP_NAMES


def _case_improcess_offers_the_same_list():
    from imswitch.improcess.model.luts import IMAGE_LUTS
    assert IMAGE_LUTS is colormaps.IMAGE_LUTS


def test_the_colormap_list_does_not_import_napari():
    tree = ast.parse(Path(colormaps.__file__).read_text(encoding='utf-8'))
    assert not [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]


def test_a_setup_without_the_field_loads_with_no_colormap():
    assert DetectorInfo(managerName='AVManager', forAcquisition=True).colormap is None
    assert DetectorInfo(managerName='AVManager', forAcquisition=True, colormap='hot').colormap == 'hot'


def test_the_detector_manager_exposes_the_configured_colormap(qapp):
    manager = DetectorsManager(
        {'A': DetectorInfo(managerName='AVManager', forAcquisition=True, colormap='hot',
                           managerProperties={'cameraListIndex': 'mock', 'avcam': {'exposure': 100, 'gain': 1}}),
         'B': DetectorInfo(managerName='AVManager', forAcquisition=True,
                           managerProperties={'cameraListIndex': 'mock', 'avcam': {'exposure': 100, 'gain': 1}})},
        updatePeriod=100)
    try:
        assert manager['A'].colormap == 'hot'
        assert manager['B'].colormap is None
    finally:
        manager.finalize()


@pytest.mark.parametrize('manager', ['HamamatsuManager', 'AVManager', 'APDManager'])
def test_the_config_editor_offers_a_drop_down_on_every_detector_type(qapp, manager):
    form = editor._schema_for_manager(manager)
    [field] = [f for f in form['top'] if f['key'] == 'colormap']
    assert field['type'] == 'select'
    assert field['opts'][0] is None and 'hot' in field['opts'] and 'grayclip' in field['opts']
    assert 'default (grayclip)' in field['option_labels'].values()


def test_the_config_editor_form_round_trips_the_value(qapp):
    form = editor._schema_for_manager('HamamatsuManager')
    [field] = [f for f in form['top'] if f['key'] == 'colormap']
    box = editor.FieldWidget(field, 'hot')
    assert box._w.currentText() == 'hot'
    box._touched = True
    assert box.get_value() == 'hot'
    unset = editor.FieldWidget(field, None)
    unset._touched = True
    assert unset.get_value() is None and unset._w.currentText() == 'default (grayclip)'
    odd = editor.FieldWidget(field, 'cividis')   # not offered, still kept
    odd._touched = True
    assert odd.get_value() == 'cividis'


def _in_child(name):
    root = str(Path(__file__).resolve().parents[4])   # the checkout under test, not an installed copy
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([root, os.environ.get('PYTHONPATH', '')]))
    result = subprocess.run([sys.executable, __file__, name], capture_output=True, text=True,
                            timeout=180, env=env)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('case', [
    'a_detector_named_like_a_colormap_is_grayclip_without_the_field',
    'the_configured_colormap_is_used',
    'an_empty_or_non_text_value_is_the_default',
    'an_unknown_colormap_warns_once_naming_detector_and_value_and_falls_back',
    'an_existing_layer_keeps_the_colormap_the_user_gave_it',
    'every_offered_colormap_resolves_in_the_imcontrol_viewer',
    'improcess_offers_the_same_list',
])
def test_live_layer_colormap(case):
    _in_child(case)


if __name__ == '__main__':
    globals()['_case_' + sys.argv[1]]()
