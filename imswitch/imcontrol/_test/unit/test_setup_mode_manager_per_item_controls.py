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

    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        'question',
        lambda *args, **kwargs: QtWidgets.QMessageBox.Yes,
    )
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


def test_compound_enable_editor_accept_cancel_and_draft_notification(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    saved = {'405': False, '488': True}
    spec = {'kind': 'fields', 'presentation': 'dialog', 'summary': 'on_off',
            'fields': [{'key': name, 'label': name, 'kind': 'bool'} for name in saved]}
    row = {'itemLabel': 'Live ON/OFF', 'value': saved, 'valuePresent': True, 'editor': spec}
    editor, getter = widget._managerValueEditor(row)
    qtbot.addWidget(editor)
    assert not editor.findChildren(QtWidgets.QComboBox)
    assert editor.findChild(QtWidgets.QLabel).text() == '1 ON · 1 OFF'
    notifications = []
    monkeypatch.setattr(widget, '_syncManagerDraftSaveEnabled', lambda: notifications.append(True))

    def run_dialog(dialog, accepted):
        combo = dialog.findChild(QtWidgets.QComboBox, '405')
        combo.setCurrentIndex(combo.findData(True))
        button = QtWidgets.QDialogButtonBox.Ok if accepted else QtWidgets.QDialogButtonBox.Cancel
        dialog.findChild(QtWidgets.QDialogButtonBox).button(button).click()
        return dialog.result()

    monkeypatch.setattr(widget, '_execDialog', lambda dialog: run_dialog(dialog, False))
    editor.findChild(QtWidgets.QPushButton).click()
    assert getter() == saved and not notifications
    monkeypatch.setattr(widget, '_execDialog', lambda dialog: run_dialog(dialog, True))
    editor.findChild(QtWidgets.QPushButton).click()
    assert getter() == {'405': True, '488': True}
    assert saved == {'405': False, '488': True}
    assert notifications == [True]
    assert editor.findChild(QtWidgets.QLabel).text() == '2 ON · 0 OFF'


def test_compound_fixed_binding_editor_keeps_reference_and_edits_only_fixed(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    spec = {'kind': 'compound_binding', 'choices': [{'label': 'Imaging', 'value': 'imaging'}],
            'fixedEditor': {'kind': 'fields', 'presentation': 'dialog', 'countLabel': 'lasers',
                            'fields': [{'key': '488', 'kind': 'float', 'minimum': 0, 'maximum': 200, 'unit': ' mW'}]},
            'fixedDefault': {'488': 44.123456789123}}
    saved = {'kind': 'follow', 'reference': 'imaging', 'fallback': {'488': 20}}
    editor, getter = widget._savedBindingEditor(spec, saved)
    qtbot.addWidget(editor)
    source = next(combo for combo in editor.findChildren(QtWidgets.QComboBox) if combo.findData('fixed') >= 0)
    assert getter() == saved
    source.setCurrentIndex(source.findData('fixed'))
    assert getter() == {'kind': 'fixed', 'value': spec['fixedDefault']}
    assert not editor.findChildren(QtWidgets.QDoubleSpinBox)

    def edit(dialog):
        field = dialog.findChild(QtWidgets.QDoubleSpinBox, '488')
        assert field.maximum() == 200 and field.suffix() == ' mW'
        field.setValue(60)
        dialog.findChild(QtWidgets.QDialogButtonBox).button(QtWidgets.QDialogButtonBox.Ok).click()
        return dialog.result()

    monkeypatch.setattr(widget, '_execDialog', edit)
    editor.findChild(QtWidgets.QPushButton).click()
    assert getter() == {'kind': 'fixed', 'value': {'488': 60.0}}
    source.setCurrentIndex(source.findData('follow'))
    assert getter() == saved


def test_new_compound_controls_capture_on_save_or_follow_without_fabricated_values(qtbot):
    from imswitch.imcontrol.view.widgets.SetupModesWidget import _CAPTURE_CURRENT_SETUP_VALUE
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    editor, getter = widget._savedBindingEditor(
        {'kind': 'compound_binding', 'choices': [{'label': 'Scan', 'value': 'scan'}]},
        None, allowCapture=True)
    qtbot.addWidget(editor)
    source = next(combo for combo in editor.findChildren(QtWidgets.QComboBox) if combo.findData('fixed') >= 0)
    assert getter() == _CAPTURE_CURRENT_SETUP_VALUE
    assert not source.model().item(source.findData('fixed')).isEnabled()
    source.setCurrentIndex(source.findData('follow'))
    assert getter() == {'kind': 'follow', 'reference': 'scan'}
    editor, getter = widget._managerValueEditor({'valuePresent': False,
        'itemLabel': 'Live ON/OFF', 'editor': {'kind': 'fields', 'presentation': 'dialog'}})
    qtbot.addWidget(editor)
    assert getter() == _CAPTURE_CURRENT_SETUP_VALUE
    assert not editor.findChild(QtWidgets.QPushButton).isEnabled()


@pytest.mark.parametrize('coupled', [False, True])
def test_update_laser_grouped_sections_independent_and_unchanged_hidden(qtbot, monkeypatch, coupled):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    sections = [{'id': 'laser/scan', 'label': 'Powers' if coupled else 'Scan powers',
                 'bindingKind': 'snapshot', 'presetNames': ['Imaging'], 'updateSelected': True},
                {'id': 'laser/enabled', 'label': 'Live ON/OFF', 'snapshotOnly': True, 'updateSelected': True}]
    if not coupled:
        sections.insert(0, {'id': 'laser/live', 'label': 'Live powers', 'bindingKind': 'snapshot',
                            'presetNames': ['Imaging'], 'updateSelected': True})
    options = {'kind': 'power_bindings', 'itemScoped': True, 'powerMode': 'coupled' if coupled else 'separated',
               'sections': sections}
    diffs = [{'id': s['id'], 'changed': s['id'] != 'laser/live', 'lines': ['- old', '+ new']}
             for s in sections]
    def accept(dialog):
        checks = {check.text(): check for check in dialog.findChildren(QtWidgets.QCheckBox)}
        assert 'Live powers' not in checks
        checks['Powers' if coupled else 'Scan powers'].setChecked(False)
        assert checks['Live ON/OFF'].isChecked()
        dialog.findChild(QtWidgets.QDialogButtonBox).button(QtWidgets.QDialogButtonBox.Save).click()
        return dialog.result()
    monkeypatch.setattr(widget, '_execDialog', accept)
    result = widget.showUpdateModeDialog('Test', [{'name': 'Laser', 'label': 'Laser', 'available': True,
        'selected': True, 'diff': {'changed': True, 'sections': diffs}, 'captureOptions': options}], [])
    assert result['selectedParts'] == {'Laser': ['laser/enabled']}


def test_new_laser_mode_can_capture_live_follow_without_scan_or_enables(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    sections = [{'id': 'laser/live', 'label': 'Live powers', 'checkable': True,
                 'included': True, 'bindingKind': 'snapshot', 'presetNames': ['Imaging']},
                {'id': 'laser/scan', 'label': 'Scan powers', 'checkable': True,
                 'included': True, 'bindingKind': 'snapshot', 'presetNames': ['RESOLFT']},
                {'id': 'laser/enabled', 'label': 'Live ON/OFF', 'checkable': True,
                 'included': True, 'snapshotOnly': True}]
    options = {'kind': 'power_bindings', 'itemScoped': True, 'powerMode': 'separated',
               'sections': sections}
    def accept(dialog):
        checks = {check.text(): check for check in dialog.findChildren(QtWidgets.QCheckBox)}
        checks['Scan powers'].setChecked(False)
        checks['Live ON/OFF'].setChecked(False)
        sources = [combo for combo in dialog.findChildren(QtWidgets.QComboBox)
                   if combo.findData('snapshot') >= 0]
        assert len(sources) == 2 and all(c.currentData() == 'snapshot' for c in sources)
        sources[0].setCurrentIndex(sources[0].findData('preset'))
        refs = next(combo for combo in dialog.findChildren(QtWidgets.QComboBox)
                    if combo.findData('Imaging') >= 0)
        refs.setCurrentIndex(refs.findData('Imaging'))
        dialog.findChild(QtWidgets.QDialogButtonBox).button(QtWidgets.QDialogButtonBox.Save).click()
        return dialog.result()
    monkeypatch.setattr(widget, '_execDialog', accept)
    result = widget.showSaveModeDialog('Test', '', '', ['Laser'], ['Laser'],
        componentCaptureOptions={'Laser': options},
        groupChoices={'general': {'Laser': {'allowed': True, 'scope': {'kind': 'all'}}}})
    captured = result['captureOptions']['Laser']['sections']
    assert [row['id'] for row in captured if row['included']] == ['laser/live']
    assert captured[0]['bindingKind'] == 'preset' and captured[0]['presetName'] == 'Imaging'


@pytest.mark.parametrize('limited', [False, True])
def test_new_scan_groups_respect_permissions_and_allow_pulse_only(qtbot, monkeypatch, limited):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    options = {'kind': 'snapshot_groups', 'allowAll': True, 'items': [
        {'id': 'scan/geometry', 'label': 'Scan geometry'},
        {'id': 'scan/pulses', 'label': 'Pulse sequence and timing'},
        {'id': 'scan/mode', 'label': 'Scan mode'},
    ]}
    scope = {'kind': 'items', 'items': ['scan/pulses']} if limited else {'kind': 'all'}

    def accept(dialog):
        checks = {check.text(): check for check in dialog.findChildren(QtWidgets.QCheckBox)}
        if limited:
            assert checks['All settings'].isHidden()
            assert checks['Scan geometry'].isHidden()
            assert checks['Scan mode'].isHidden()
        else:
            assert checks['All settings'].isChecked()
            checks['All settings'].setChecked(False)
            checks['Scan geometry'].setChecked(False)
            checks['Scan mode'].setChecked(False)
        assert checks['Pulse sequence and timing'].isChecked()
        dialog.findChild(QtWidgets.QDialogButtonBox).button(QtWidgets.QDialogButtonBox.Save).click()
        return dialog.result()

    monkeypatch.setattr(widget, '_execDialog', accept)
    result = widget.showSaveModeDialog('Test', '', '', ['Scan'], ['Scan'],
        componentCaptureOptions={'Scan': options},
        groupChoices={'general': {'Scan': {'allowed': True, 'scope': scope}}})
    assert result['captureOptions']['Scan'] == {'kind': 'snapshot_groups', 'all': False,
                                                'items': ['scan/pulses']}


def test_scan_update_has_independent_changed_sections(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    diff = {'changed': True, 'itemScoped': True, 'sections': [
        {'id': 'scan/geometry', 'label': 'Scan geometry', 'changed': True, 'lines': ['old → new']},
        {'id': 'scan/pulses', 'label': 'Pulse sequence and timing', 'changed': True, 'lines': ['old → new']},
        {'id': 'scan/mode', 'label': 'Scan mode', 'changed': False, 'lines': []},
    ]}

    def accept(dialog):
        checks = {check.text(): check for check in dialog.findChildren(QtWidgets.QCheckBox)}
        assert 'Scan mode' not in checks
        checks['Scan geometry'].setChecked(False)
        dialog.findChild(QtWidgets.QDialogButtonBox).button(QtWidgets.QDialogButtonBox.Save).click()
        return dialog.result()

    monkeypatch.setattr(widget, '_execDialog', accept)
    result = widget.showUpdateModeDialog('Test', [{'name': 'Scan', 'label': 'Scan',
        'available': True, 'selected': True, 'diff': diff}], [])
    assert result['selectedParts'] == {'Scan': ['scan/pulses']}


@pytest.mark.parametrize('proceed', [False, True])
def test_required_mode_failure_dialog_has_safe_default(qtbot, monkeypatch, proceed):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)

    def choose(dialog):
        assert dialog.windowTitle() == 'Required Setup Mode failed'
        assert 'has not been applied' in dialog.text()
        assert 'refused move' in dialog.informativeText()
        assert dialog.checkBox() is not None
        dialog.checkBox().setChecked(True)
        cancel = dialog.button(QtWidgets.QMessageBox.Cancel)
        assert dialog.defaultButton() == cancel
        assert dialog.escapeButton() == cancel
        apply = next(button for button in dialog.buttons() if button.text() == 'Apply anyway')
        (apply if proceed else cancel).click()

    monkeypatch.setattr(widget, '_execDialog', choose)
    assert widget.confirmRequiredSetupModeFailure('3D', 'Path', ['refused move'], ['Leica']) == (proceed, proceed)
