"""Qt regression tests for per-preset item ownership in the Manager."""

import pytest

pytest.importorskip('qtpy')
from qtpy import QtWidgets

from imswitch.imcontrol.view.widgets.SetupModesWidget import SetupModesWidget

pytestmark = pytest.mark.nohardware


def test_manager_removes_only_one_camera_roi_and_exposes_direct_port_editor(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    detector_items = [
        ('detector/CAM/roi', 'CAM', {'x0': 0, 'y0': 0, 'width': 512, 'height': 512}),
        ('detector/IntermPlaneCam/roi', 'IntermPlaneCam',
         {'x0': 10, 'y0': 10, 'width': 128, 'height': 128}),
    ]
    controls = []
    for item_id, name, value in detector_items:
        controls.append({
            'componentName': 'Settings', 'componentLabel': name,
            'itemId': item_id, 'itemLabel': 'ROI', 'value': value,
            'valueText': str(value), 'valuePresent': True,
            'included': True, 'selected': True, 'editable': False,
        })
    controls.append({
        'componentName': 'LeicaStand', 'componentLabel': 'Leica stand',
        'itemId': 'stand/port', 'itemLabel': 'Port', 'value': None,
        'valueText': 'Capture current on Save', 'valuePresent': False,
        'included': False, 'selected': False, 'editable': True,
        'editor': {'kind': 'enum', 'choices': [
            {'label': 'Left', 'value': 'Left'},
            {'label': 'Right', 'value': 'Right'},
        ]},
    })
    details = {
        'name': 'Sample', 'groupId': 'plane', 'groupLabel': 'Observation plane',
        'description': '', 'shortcut': '', 'requirements': {},
        'includedComponents': ['Settings'], 'savedComponents': ['Settings'],
        'presetScopes': {'Settings': {'kind': 'items', 'items': [
            'detector/CAM/roi', 'detector/IntermPlaneCam/roi',
        ]}},
        'availableComponents': {
            'Settings': {'label': 'Detector', 'allowed': True,
                         'scope': {'kind': 'items', 'items': [
                             'detector/CAM/roi', 'detector/IntermPlaneCam/roi']},
                         'items': []},
            'LeicaStand': {'label': 'Leica stand', 'allowed': True,
                           'scope': {'kind': 'items', 'items': ['stand/port']},
                           'items': [{'id': 'stand/port', 'label': 'Port',
                                      'section': 'Leica stand'}]},
        },
        'controls': controls,
    }

    def inspect(dialog):
        dialog.show()
        QtWidgets.QApplication.processEvents()
        widget._beginManagerEdit()
        table = widget._setupModeManagerWidgets['controlsTable']
        assert table.rowCount() == 2
        assert [table.item(index, 0).text() for index in range(2)] == [
            'CAM', 'IntermPlaneCam']
        widget._removeManagerSetting('Settings', 'detector/IntermPlaneCam/roi')
        assert table.rowCount() == 1
        assert widget._managerDraft['selectedScopes']['Settings']['items'] == [
            'detector/CAM/roi']
        # Add an unrecorded Leica port, without reading hardware.
        widget._managerDraft['selectedScopes']['LeicaStand'] = {
            'kind': 'items', 'items': ['stand/port']}
        widget._managerDraft['includedComponents'].append('LeicaStand')
        widget._populateManagerControls(controls)
        assert table.rowCount() == 2
        port_editor = table.cellWidget(1, 2)
        assert isinstance(port_editor, QtWidgets.QComboBox)
        assert port_editor.itemText(0) == 'Capture current on Save'
        port_editor.setCurrentIndex(port_editor.findData('Right'))
        widget._captureManagerInlineDraftValues()
        assert widget._managerDraft['pendingItemValues'][('LeicaStand', 'stand/port')] == 'Right'
        dialog.reject()

    monkeypatch.setattr(widget, '_execDialog', inspect)
    widget.showSetupModeManagerDialog(
        [details], groups=[{'id': 'plane', 'label': 'Observation plane', 'order': 0}],
        selectedName='Sample',
    )


def test_manager_roi_editor_selects_fixed_or_follow_without_hardware(qtbot):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    widget._managerDraft = {'pendingItemValues': {}}
    row = {
        'componentName': 'Settings', 'itemId': 'detector/CAM/roi',
        'value': None, 'valuePresent': False,
        'editor': {'kind': 'roi', 'fullShape': [2048, 2048],
                   'choices': [{'label': 'Full chip', 'value': 'Full chip'},
                               {'label': 'Main', 'value': 'Main'}]},
    }
    editor, get_value = widget._managerValueEditor(row)
    qtbot.addWidget(editor)
    combos = editor.findChildren(QtWidgets.QComboBox)
    assert len(combos) == 2
    source, preset = combos
    assert source.currentData() == 'capture'
    assert get_value() == '__imswitch_capture_current_setup_value__'
    source.setCurrentIndex(source.findData('follow'))
    preset.setCurrentIndex(preset.findData('Main'))
    assert get_value() == {'kind': 'follow', 'preset': 'Main'}
    source.setCurrentIndex(source.findData('fixed'))
    spinboxes = editor.findChildren(QtWidgets.QSpinBox)
    assert len(spinboxes) == 4
    for field, value in zip(spinboxes, (4, 8, 320, 240)):
        field.setValue(value)
    assert get_value() == {
        'kind': 'fixed', 'coordinates': [4, 8, 320, 240],
    }


def test_manager_rotator_binding_editor_preserves_deleted_id_and_switches_source(qtbot):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    widget._managerDraft = {'pendingItemValues': {}}
    row = {'componentName': 'Rotator', 'itemId': 'rotator/HWP/position',
           'value': {'kind': 'follow', 'positionId': 'deleted'}, 'valuePresent': True,
           'editor': {'kind': 'scalar_binding', 'unit': '°',
                      'choices': [{'label': 'Horizontal', 'value': 'a'}]}}
    editor, getter = widget._managerValueEditor(row)
    qtbot.addWidget(editor)
    source, positions = editor.findChildren(QtWidgets.QComboBox)
    assert getter() == row['value']
    assert positions.currentText() == 'Unavailable: deleted'
    source.setCurrentIndex(source.findData('fixed'))
    editor.findChild(QtWidgets.QDoubleSpinBox).setValue(-450.25)
    assert getter() == {'kind': 'fixed', 'angleDeg': -450.25}
    source.setCurrentIndex(source.findData('follow'))
    positions.setCurrentIndex(positions.findData('a'))
    assert getter() == {'kind': 'follow', 'positionId': 'a'}
    # An unnamed rotator may still capture or explicitly store an angle.
    row.update(value=None, valuePresent=False, editor={'kind': 'scalar_binding', 'choices': []})
    editor2, getter2 = widget._managerValueEditor(row)
    qtbot.addWidget(editor2)
    source2 = editor2.findChildren(QtWidgets.QComboBox)[0]
    assert getter2() == '__imswitch_capture_current_setup_value__'
    assert source2.findData('follow') == -1
    source2.setCurrentIndex(source2.findData('fixed'))
    editor2.findChild(QtWidgets.QDoubleSpinBox).setValue(23.4)
    assert getter2() == {'kind': 'fixed', 'angleDeg': 23.4}


def test_shared_binding_source_capture_and_missing_reference(qtbot):
    from imswitch.imcontrol.view.widgets.SetupModeBindingEditor import addBindingSourceControls
    widget = QtWidgets.QWidget()
    qtbot.addWidget(widget)
    layout = QtWidgets.QHBoxLayout(widget)
    source, refs = addBindingSourceControls(layout, [{'value': 'a', 'label': 'A'}], capture=True)
    assert source.currentData() == 'fixed'
    assert refs.isHidden()
    source.setCurrentIndex(source.findData('follow'))
    assert not refs.isHidden()
    assert refs.currentData() is None  # explicit reference selection required
    refs.setCurrentIndex(refs.findData('a'))
    assert refs.currentData() == 'a'
    source2, refs2 = addBindingSourceControls(layout, [], kind='follow',
                                             reference='deleted', capture=True)
    assert source2.currentData() == 'follow'
    assert refs2.currentData() == 'deleted'
    assert refs2.currentText() == 'Unavailable: deleted'
    source3, _ = addBindingSourceControls(layout, [], capture=True)
    assert source3.findData('follow') == -1


def test_manager_grouped_laser_uses_shared_source_editor(qtbot):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    power = {'kind': 'follow', 'reference': 'deleted', 'fallback': {'488': 40.0}}
    editor, getter = widget._savedBindingEditor({'kind': 'power_binding', 'choices': [],
                                               'fixedDefault': {'488': 40.0}}, power)
    qtbot.addWidget(editor)
    source, refs = editor.findChildren(QtWidgets.QComboBox)
    assert refs.currentText() == 'Unavailable: deleted' and getter() == power
    source.setCurrentIndex(source.findData('fixed'))
    assert getter() == {'kind': 'fixed', 'value': {'488': 40.0}}


def test_new_dialog_collects_only_group_owned_binding_rows(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    options = {'kind': 'bindings', 'items': [
        {'id': 'roi1', 'label': 'Camera 1', 'kind': 'fixed', 'choices': [{'label': 'A', 'value': 'a'}]},
        {'id': 'roi2', 'label': 'Camera 2', 'kind': 'fixed', 'choices': [{'label': 'B', 'value': 'b'}]},
    ]}
    def accept(dialog):
        dialog.show()
        QtWidgets.QApplication.processEvents()
        combos = dialog.findChildren(QtWidgets.QComboBox)
        sources = [combo for combo in combos if combo.findData('fixed') >= 0]
        assert len(sources) == 2
        assert [source.isVisible() for source in sources] == [True, False]
        sources[0].setCurrentIndex(sources[0].findData('follow'))
        refs = next(combo for combo in combos if combo.findData('a') >= 0)
        refs.setCurrentIndex(refs.findData('a'))
        dialog.findChild(QtWidgets.QDialogButtonBox).button(QtWidgets.QDialogButtonBox.Save).click()
        return dialog.result()
    monkeypatch.setattr(widget, '_execDialog', accept)
    result = widget.showSaveModeDialog('New', '', '', ['Settings'], ['Settings'],
        componentCaptureOptions={'Settings': options},
        groupChoices={'general': {'Settings': {'allowed': True, 'scope': {'kind': 'items', 'items': ['roi1']}}}})
    assert result['captureOptions'] == {'Settings': {'bindings': {'roi1': {'kind': 'follow', 'reference': 'a'}}}}
