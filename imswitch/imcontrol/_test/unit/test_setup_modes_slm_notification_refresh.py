"""Hardware-free tests for lightweight SLM-driven Setup Mode status refreshes."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.nohardware


def _refresh_controller():
    """Load only the refresh methods; ImSwitch/Qt startup is not required."""
    path = Path(__file__).parents[2] / 'controller/controllers/SetupModesController.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    controller = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                      and node.name == 'SetupModesController')
    functions = [node for node in controller.body if isinstance(node, ast.FunctionDef)
                 and node.name in ('_onSlmStateChanged', '_refreshForSlmChange')]
    cls = ast.ClassDef(name='RefreshController', bases=[], keywords=[],
                       body=functions, decorator_list=[])
    module = ast.Module(body=[cls], type_ignores=[])
    ns = {}
    exec(compile(ast.fix_missing_locations(module), str(path), 'exec'), ns)
    return ns['RefreshController']


class FakeTimer:
    def __init__(self):
        self.active = False
        self.started = []

    def isActive(self):
        return self.active

    def start(self, duration):
        self.started.append(duration)
        self.active = True


def _rig(*, selected=True, status_updater=True):
    controller = _refresh_controller()()
    controller._setupModeController = object()
    controller._selectedModeNames = {'plane': 'Intermediate'} if selected else {}
    controller._slmStructureChanged = False
    controller._slmUploadNeedsVerification = False
    controller._slmHostBridge = SimpleNamespace(has_upload_errors=Mock(return_value=False))
    controller._slmStateRefreshTimer = FakeTimer()
    controller._selectionStatuses = Mock(return_value={'plane': 'modified'})
    controller._activeModeMapping = Mock(return_value={'plane': 'Intermediate'})
    controller.refreshModes = Mock()
    widget = SimpleNamespace()
    if status_updater:
        widget.setModeStatuses = Mock()
    controller._widget = widget
    return controller


def _event(kind):
    return SimpleNamespace(kind=kind)


def test_frame_events_do_not_rebuild_or_schedule_status_refresh():
    controller = _rig()
    for _ in range(20):
        controller._onSlmStateChanged(_event('frame'))
    assert controller._slmStateRefreshTimer.started == []
    controller._selectionStatuses.assert_not_called()
    controller.refreshModes.assert_not_called()


def test_parameter_changes_coalesce_and_only_update_statuses():
    controller = _rig()
    for kind in ('section', 'parameters', 'measurement_plane', 'configuration',
                 'control_mode', 'parameter_error'):
        controller._onSlmStateChanged(_event(kind))
    assert controller._slmStateRefreshTimer.started == [120]
    controller._refreshForSlmChange()
    controller._selectionStatuses.assert_called_once_with({'plane': 'Intermediate'})
    controller._widget.setModeStatuses.assert_called_once_with(
        {'plane': 'modified'}, selectedNames={'plane': 'Intermediate'},
        activeNames={'plane': 'Intermediate'})
    controller.refreshModes.assert_not_called()


@pytest.mark.parametrize("kind", ["session_added", "observation_plane_catalog"])
def test_session_membership_change_requests_full_refresh_even_without_selection(kind):
    controller = _rig(selected=False)
    controller._onSlmStateChanged(_event(kind))
    assert controller._slmStateRefreshTimer.started == [120]
    controller._refreshForSlmChange()
    controller.refreshModes.assert_called_once_with()
    controller._selectionStatuses.assert_not_called()


def test_no_refresh_when_no_selected_mode_for_value_changes():
    controller = _rig(selected=False)
    controller._onSlmStateChanged(_event('section'))
    assert controller._slmStateRefreshTimer.started == []


def test_compatibility_fallback_for_older_widgets():
    controller = _rig(status_updater=False)
    controller._refreshForSlmChange()
    controller.refreshModes.assert_called_once_with()


def test_unknown_events_do_not_refresh():
    controller = _rig()
    controller._onSlmStateChanged(_event('unknown'))
    assert controller._slmStateRefreshTimer.started == []


def test_upload_failure_can_recover_on_next_successfully_published_frame():
    controller = _rig()
    controller._onSlmStateChanged(_event('upload_failed'))
    assert controller._slmUploadNeedsVerification
    controller._slmStateRefreshTimer.active = False
    controller._onSlmStateChanged(_event('frame'))
    assert controller._slmStateRefreshTimer.started == [120, 120]
    controller._selectionStatuses.return_value = {'plane': 'applied'}
    controller._refreshForSlmChange()
    assert not controller._slmUploadNeedsVerification
    controller._slmStateRefreshTimer.active = False
    controller._onSlmStateChanged(_event('frame'))
    assert controller._slmStateRefreshTimer.started == [120, 120]


def test_catalog_change_refreshes_open_manager_choices():
    controller = _rig()
    controller._widget.getSetupModeManagerSelectedName = Mock(return_value='Intermediate')
    controller._refreshModeManager = Mock()
    controller._onSlmStateChanged(_event('observation_plane_catalog'))
    controller._refreshForSlmChange()
    controller.refreshModes.assert_called_once_with()
    controller._refreshModeManager.assert_called_once_with('Intermediate')


def test_upload_retry_refresh_continues_if_another_control_is_modified():
    controller = _rig()
    controller._slmHostBridge.has_upload_errors.return_value = True
    controller._onSlmStateChanged(_event('upload_failed'))
    controller._refreshForSlmChange()
    assert controller._slmUploadNeedsVerification
    controller._slmHostBridge.has_upload_errors.return_value = False
    controller._refreshForSlmChange()
    assert not controller._slmUploadNeedsVerification
