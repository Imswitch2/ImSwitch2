"""Qt regression tests for in-place SLM-driven Setup Mode status updates."""
import pytest

pytest.importorskip('qtpy')

from qtpy import QtCore, QtWidgets
from imswitch.imcontrol.view.widgets.SetupModesWidget import SetupModesWidget

pytestmark = pytest.mark.nohardware


def test_compact_status_updates_without_rebuilding_mode_rows(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    groups = [{'id': 'general', 'label': 'Mode', 'order': 0,
               'showInCompactWidget': True}]
    summaries = [{'name': 'Align', 'displayName': 'Align', 'groupId': 'general'}]
    widget.setModeGroups(groups, summaries, {'general': 'Align'},
                         statuses={'general': 'applied'})
    combo = widget._groupRows['general']['combo']
    original_count = combo.count()

    def no_rebuild(*_args, **_kwargs):
        raise AssertionError('SLM status must not rebuild the mode selector')

    monkeypatch.setattr(widget, '_rebuildDynamicGroupRows', no_rebuild)
    for _ in range(3):
        widget.setModeStatuses({'general': 'modified'},
                               selectedNames={'general': 'Align'},
                               activeNames={'general': 'Align'})
    assert combo.count() == original_count
    assert combo.itemText(combo.findData('Align')) == 'Align [modified]'
    widget.setModeStatuses({'general': 'applied'},
                           selectedNames={'general': 'Align'},
                           activeNames={'general': 'Align'})
    assert combo.itemText(combo.findData('Align')) == 'Align'


def test_manager_status_updates_without_rebuilding_details_or_draft(qtbot, monkeypatch):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    mode = {'name': 'Align', 'displayName': 'Align', 'groupId': 'general',
            'groupLabel': 'Mode', 'description': '', 'shortcut': '',
            'requirements': {}, 'requirementLabels': [], 'includedComponents': [],
            'savedComponents': [], 'availableComponents': {}, 'controls': []}

    def inspect(dialog):
        dialog.show()
        QtWidgets.QApplication.processEvents()
        modeList = widget._setupModeManagerWidgets['modeList']
        widget._managerDraft = {'unsaved': True}

        def no_rebuild(*_args, **_kwargs):
            raise AssertionError('Live state change must not reset manager controls')

        monkeypatch.setattr(widget, '_updateSetupModeManagerDetails', no_rebuild)
        widget.setModeStatuses({'general': 'modified'},
                               selectedNames={'general': 'Align'},
                               activeNames={'general': 'Align'})
        row = next(i for i in range(modeList.count())
                   if modeList.item(i).data(QtCore.Qt.UserRole) == 'Align')
        assert '(Modified)' in modeList.item(row).text()
        assert widget._managerDraft == {'unsaved': True}
        widget._managerDraft = None  # The sentinel above is not a real draft.
        dialog.reject()

    monkeypatch.setattr(widget, '_execDialog', inspect)
    widget.showSetupModeManagerDialog(
        [mode], groups=[{'id': 'general', 'label': 'Mode', 'order': 0}],
        selectedName='Align', selectedNames={'general': 'Align'},
        statuses={'general': 'applied'})


def test_canonical_scalar_binding_editor_reuses_existing_controls(qtbot):
    widget = SetupModesWidget({})
    qtbot.addWidget(widget)
    spec = {'kind': 'scalar_binding', 'referenceKey': 'reference', 'valueKey': 'value',
            'unit': ' mm', 'choices': [{'label': 'Configuration', 'value': 'configuration'}]}
    for value in ({'kind': 'fixed', 'value': -225.5},
                  {'kind': 'follow', 'reference': 'configuration', 'fallback': 200.0}):
        control, get_value = widget._savedBindingEditor(spec, value)
        qtbot.addWidget(control)
        assert get_value() == value
