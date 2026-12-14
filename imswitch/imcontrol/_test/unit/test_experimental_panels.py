"""Panels that ship unfinished are marked experimental: the registry says
what does not work, the Config Studio's widget picker shows it, ImControl
logs it when a setup lists one, and no shipped setup lists one."""
import json
from importlib import import_module
from pathlib import Path

import pytest

from imswitch.imcontrol.model import panels

pytestmark = pytest.mark.nohardware

SHIPPED = (Path(__file__).resolve().parents[3] / '_data' / 'user_defaults'
           / 'imcontrol_setups')
EXPERIMENTAL = {'RotationScan', 'BFTimelapse', 'MotCorr'}


def test_the_registry_names_the_experimental_panels_and_what_does_not_work():
    marked = {key for key, spec in panels.PANELS.items() if spec.experimental}
    assert marked == EXPERIMENTAL
    for key in marked:
        assert panels.PANELS[key].experimental.strip().endswith('.')
        # None can be added while ImSwitch runs: only a setup file lists them.
        assert not panels.PANELS[key].runtimeLoadable


def test_the_note_names_the_panel_and_is_empty_for_every_other_panel():
    note = panels.experimentalNote('RotationScan')
    assert note.startswith('RotationScan (RotationScan) is experimental. ')
    assert 'calibration' in note
    assert panels.experimentalNote('Laser') == ''
    assert panels.experimentalNote('NoSuchPanel') == ''


@pytest.mark.parametrize('path', sorted(SHIPPED.rglob('*.json')),
                         ids=lambda path: path.name)
def test_no_shipped_setup_lists_an_experimental_panel(path):
    data = json.loads(path.read_text(encoding='utf-8'))
    listed = data.get('availableWidgets')
    if not isinstance(listed, list):
        return
    placed = [key for column in (data.get('widgetLayout') or {}).values()
              for row in column for key in row]
    assert not (set(listed) | set(placed)) & EXPERIMENTAL


def test_the_widget_picker_marks_experimental_panels(qapp):
    from imswitch.imcontrol.view.configeditor import editor

    dialog = editor.WidgetPickerDialog(['Laser'])
    try:
        for key in EXPERIMENTAL:
            box = dialog._checkboxes[key]
            assert box.text().endswith('(experimental)')
            assert panels.PANELS[key].experimental in box.toolTip()
            assert not box.isChecked()
        assert '(experimental)' not in dialog._checkboxes['Laser'].text()
        assert dialog._checkboxes['Laser'].toolTip() == ''
    finally:
        dialog.deleteLater()


def test_imcontrol_logs_what_does_not_work_when_a_setup_lists_one(monkeypatch):
    """The panel is still built (or, failing, left out as any optional panel
    is): the note only tells the operator what to expect."""
    viewModule = import_module('imswitch.imcontrol.view.ImConMainView')

    logged, built = [], []

    class _Logger:
        def warning(self, message, *args, **kwargs):
            logged.append(message)

    class _Dock:
        def addWidget(self, widget):
            pass

    class _View:
        """What ``_buildPanelDocks`` uses of the main view."""
        _ImConMainView__logger = _Logger()
        _isKnownWidget = staticmethod(viewModule.ImConMainView._isKnownWidget)
        _createPanelWidget = staticmethod(built.append)
        docks = {}
        widgets = {'RotationScan': object(), 'Rotator': object()}

    monkeypatch.setattr(viewModule, 'titledDock', lambda *a, **k: _Dock())
    keys = viewModule.ImConMainView._buildPanelDocks(_View(), {
        'RotationScan': viewModule._DockInfo(name='RotationScan'),
        'Rotator': viewModule._DockInfo(name='Rotator'),
    })
    assert keys == ['RotationScan', 'Rotator'] and built == keys
    assert len(logged) == 1
    assert 'RotationScan' in logged[0] and 'experimental' in logged[0]
