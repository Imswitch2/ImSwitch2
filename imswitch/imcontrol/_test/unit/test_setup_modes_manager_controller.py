from unittest.mock import Mock

import pytest

from imswitch.imcontrol.controller.controllers.SetupModesController import SetupModesController


pytestmark = pytest.mark.nohardware


def _make_controller(widget, backend):
    controller = SetupModesController.__new__(SetupModesController)
    controller._widget = widget
    controller._setupModeController = backend
    controller._logger = Mock()
    # This lightweight fixture bypasses the controller constructor. Supply
    # the state used by its real selection and preset-editing methods.
    controller._setupInfo = None
    controller._activeModeNames = {}
    controller._selectedModeNames = {}
    controller._activeModeName = None
    controller.refreshModes = Mock()
    controller._refreshModeManager = Mock()
    controller._ensureShortcutAvailable = Mock(return_value=True)
    controller._modeExists = lambda name: name in backend.listSetupModes()
    if isinstance(backend, Mock):
        backend.getSetupModeGroupOwnership.return_value = {}
        backend.isSetupModeGroupOwnershipExplicit.return_value = False
    return controller


def test_manager_rename_targets_manager_mode_without_changing_main_selection():
    widget = Mock()
    widget.getSelectedModeName.return_value = "Main active"
    widget.showNameDialog.return_value = "Renamed"
    backend = Mock()
    backend.listSetupModes.return_value = ["Main active", "Other"]

    controller = _make_controller(widget, backend)
    controller.renameModeByName("Other")

    backend.renameSetupMode.assert_called_once_with("Other", "Renamed")
    controller.refreshModes.assert_called_once_with("Main active")
    controller._refreshModeManager.assert_called_once_with("Renamed")


def test_manager_duplicate_targets_manager_mode_and_selects_copy_in_manager():
    widget = Mock()
    widget.getSelectedModeName.return_value = "Main active"
    widget.showNameDialog.return_value = "Other copy"
    backend = Mock()
    backend.listSetupModes.return_value = ["Main active", "Other"]

    controller = _make_controller(widget, backend)
    controller._uniqueCopyName = Mock(return_value="Other copy")
    controller.duplicateModeByName("Other")

    backend.duplicateSetupMode.assert_called_once_with(
        "Other", "Other copy", shortcut=""
    )
    controller.refreshModes.assert_called_once_with("Main active")
    controller._refreshModeManager.assert_called_once_with("Other copy")


def test_manager_components_can_add_new_without_recapturing_existing():
    widget = Mock()
    widget.getSelectedModeName.return_value = 'Main active'
    widget.showModeComponentsDialog.return_value = ['Scan', 'Laser']
    backend = Mock()
    backend.getSetupMode.return_value = {
        'name': 'Other', 'groupId': 'general',
        'includedComponents': ['Scan'], 'state': {'Scan': {'step': 1}},
    }
    backend.getSetupModeGroupCaptureChoices.return_value = {
        'Scan': {'allowed': True, 'summary': 'All settings'},
        'Laser': {'allowed': True, 'summary': 'All settings'},
    }
    backend.setSetupModePresetComponents.return_value = {'warnings': []}
    controller = _make_controller(widget, backend)
    controller._componentLabel = lambda name: name
    controller.editModeComponents('Other')
    backend.setSetupModePresetComponents.assert_called_once_with(
        'Other', ['Scan', 'Laser']
    )
    widget.showModeComponentsDialog.assert_called_once_with(
        'Other', [
            {'name': 'Scan', 'label': 'Scan', 'allowed': True,
             'summary': 'All settings', 'saved': True},
            {'name': 'Laser', 'label': 'Laser', 'allowed': True,
             'summary': 'All settings', 'saved': False},
        ], ['Scan']
    )
    controller.refreshModes.assert_called_once_with('Main active')
    controller._refreshModeManager.assert_called_once_with('Other')


def test_manager_load_uses_normal_apply_path():
    widget = Mock()
    backend = Mock()
    controller = _make_controller(widget, backend)
    controller._applyMode = Mock(return_value=True)

    controller.loadModeFromManager("Other")

    controller._applyMode.assert_called_once_with("Other", source="manager")


def test_manager_delete_preserves_unrelated_main_selection():
    widget = Mock()
    widget.getSelectedModeName.return_value = "Main active"
    widget.askDeleteMode.return_value = True
    backend = Mock()

    controller = _make_controller(widget, backend)
    controller.deleteModeByName("Other")

    backend.deleteSetupMode.assert_called_once_with("Other")
    controller.refreshModes.assert_called_once_with("Main active")
    controller._refreshModeManager.assert_called_once_with(None)


def test_manager_shortcut_targets_manager_mode_without_changing_main_selection():
    widget = Mock()
    widget.getSelectedModeName.return_value = "Main active"
    widget.showShortcutDialog.return_value = "F8"
    backend = Mock()
    backend.listSetupModes.return_value = ["Main active", "Other"]
    backend.getSetupMode.return_value = {"name": "Other", "shortcut": ""}

    controller = _make_controller(widget, backend)
    controller.setShortcutByName("Other")

    widget.showShortcutDialog.assert_called_once_with("Other", "")
    backend.updateSetupModeMetadata.assert_called_once_with("Other", shortcut="F8")
    controller.refreshModes.assert_called_once_with("Main active")
    controller._refreshModeManager.assert_called_once_with("Other")


def test_manager_description_targets_manager_mode_without_changing_main_selection():
    widget = Mock()
    widget.getSelectedModeName.return_value = "Main active"
    widget.showDescriptionDialog.return_value = "Updated description"
    backend = Mock()
    backend.getSetupMode.return_value = {
        "name": "Other",
        "description": "Old description",
    }

    controller = _make_controller(widget, backend)
    controller.editDescriptionByName("Other")

    widget.showDescriptionDialog.assert_called_once_with(
        "Other", "Old description"
    )
    backend.updateSetupModeMetadata.assert_called_once_with(
        "Other", description="Updated description"
    )
    controller.refreshModes.assert_called_once_with("Main active")
    controller._refreshModeManager.assert_called_once_with("Other")


def test_selective_update_preserves_dormant_component_payload():
    widget = Mock()
    widget.getSelectedModeName.return_value = "Mode"
    widget.showUpdateModeDialog.return_value = {
        "components": ["Scan"],
        "selectedParts": {},
        "captureOptions": {},
    }
    backend = Mock()
    saved_mode = {
        "name": "Mode",
        "includedComponents": ["Scan"],
        "state": {
            "Scan": {"step": 1},
            "Laser": {"power": 80},
        },
    }
    backend.listSetupModes.return_value = ["Mode"]
    backend.getSetupMode.return_value = saved_mode
    backend.getSetupModeUpdateScopes.return_value = {'Scan': {'kind': 'all'}}
    backend.snapshotSetupModeRuntimeState.return_value = {
        "state": {"Scan": {"step": 2}},
        "warnings": [],
    }
    backend.getSetupModeUpdateCaptureOptions.return_value = None
    backend.prepareSetupModeStateSnapshot.return_value = {
        "state": {"Scan": {"step": 2}},
        "warnings": [],
    }
    backend.mergeSetupModeComponentState.return_value = {"step": 2}
    backend.saveSetupModeFromState.return_value = {"mode": {}, "warnings": []}

    controller = _make_controller(widget, backend)
    controller._buildUpdateSummaries = Mock(return_value=[])
    controller._showWarnings = Mock()
    controller.updateCurrentMode()

    backend.snapshotSetupModeRuntimeState.assert_called_once_with(["Scan"])
    controller._buildUpdateSummaries.assert_called_once_with(
        saved_mode, backend.prepareSetupModeStateSnapshot.return_value,
        {'Scan': None}, stateScopes=backend.getSetupModeUpdateScopes.return_value,
        runtimeSnapshot=backend.snapshotSetupModeRuntimeState.return_value,
    )
    saved_args = backend.saveSetupModeFromState.call_args
    assert saved_args.args[0] == "Mode"
    assert saved_args.args[1] == {
        "Scan": {"step": 2},
        "Laser": {"power": 80},
    }
    assert saved_args.kwargs["includedComponents"] == ["Scan"]


def test_manager_details_label_inactive_state_and_show_its_summary():
    widget = Mock()
    backend = Mock()
    backend.listSetupModes.return_value = ["Mode"]
    backend.getSetupModeComponentLabel.side_effect = lambda name: {
        "Scan": "Scan",
        "Laser": "Lasers",
    }.get(name, name)
    backend.describeModeComponent.side_effect = lambda name, state: [str(state)]

    controller = _make_controller(widget, backend)
    controller._summarizeSmartModeRoles = Mock(return_value=[])
    details = controller._makeInspectModeDetails({
        "name": "Mode",
        "description": "",
        "shortcut": None,
        "includedComponents": ["Scan"],
        "state": {
            "Scan": {"step": 1},
            "Laser": {"power": 80},
        },
    })

    assert details["includedComponentLabels"] == ["Scan"]
    assert details["inactiveComponentLabels"] == ["Lasers"]
    assert details["stateSummary"] == [
        "Scan:",
        "  {'step': 1}",
        "",
        "Lasers (inactive):",
        "  {'power': 80}",
    ]


def test_active_modes_are_independent_per_group():
    widget = Mock()
    backend = Mock()
    controller = _make_controller(widget, backend)

    controller._setActiveMode("3D", {"name": "3D", "groupId": "general"})
    controller._setActiveMode(
        "Intermediate", {"name": "Intermediate", "groupId": "observation_plane"}
    )

    assert controller._activeModeMapping() == {
        "general": "3D",
        "observation_plane": "Intermediate",
    }
    assert controller._activeModeName == "3D"


def test_mode_summary_exposes_group_metadata():
    widget = Mock()
    backend = Mock()
    backend.getSetupModeGroup.return_value = {
        "id": "observation_plane",
        "label": "Observation plane",
    }
    controller = _make_controller(widget, backend)
    controller._summarizeSmartModeRoles = Mock(return_value=[])
    controller._componentLabel = lambda name: name

    summary = controller._makeModeSummary({
        "name": "Intermediate",
        "groupId": "observation_plane",
        "state": {},
    })

    assert summary["groupId"] == "observation_plane"
    assert summary["groupLabel"] == "Observation plane"


def test_group_controls_editor_persists_explicit_ownership():
    widget = Mock()
    widget.showGroupControlsDialog.return_value = {
        "FlipMirror": {
            "kind": "items",
            "items": ["mirror/DetectionPath/state"],
        }
    }
    backend = Mock()
    backend.getSetupModeGroup.return_value = {
        "id": "observation_plane",
        "label": "Observation plane",
    }
    backend.getSetupModeGroupControlOptions.return_value = {
        "groupId": "observation_plane",
        "explicit": False,
        "components": [
            {
                "name": "FlipMirror",
                "label": "Flip mirrors",
                "scope": {"kind": "all"},
                "items": [
                    {
                        "id": "mirror/DetectionPath/state",
                        "label": "Detection path",
                    }
                ],
            }
        ],
    }

    controller = _make_controller(widget, backend)
    controller.editGroupControls("observation_plane")

    widget.showGroupControlsDialog.assert_called_once_with(
        "Observation plane",
        backend.getSetupModeGroupControlOptions.return_value["components"],
    )
    backend.setSetupModeGroupOwnership.assert_called_once_with(
        "observation_plane",
        {
            "FlipMirror": {
                "kind": "items",
                "items": ["mirror/DetectionPath/state"],
            }
        },
    )
    controller.refreshModes.assert_called_once_with()
    controller._refreshModeManager.assert_called_once_with()


def _make_selection_controller(widget, backend, modes, groups):
    """Exercise the real selector refresh/apply path with an in-memory backend."""
    controller = _make_controller(widget, backend)
    controller._selectedModeNames = {}
    controller._safetySettings = {}
    controller._showWarnings = Mock()
    controller._rebuildShortcuts = Mock()
    controller._makeModeSummary = lambda mode: {
        "name": mode["name"], "groupId": mode.get("groupId", "general")
    }
    controller.refreshModes = SetupModesController.refreshModes.__get__(controller)
    backend.listSetupModeGroups.return_value = groups
    backend.listSetupModes.return_value = list(modes)
    backend.getSetupMode.side_effect = lambda name: modes[name]
    backend.getSetupModeHazards.return_value = []
    return controller


def test_warning_apply_retains_selection_without_claiming_clean_hardware_state():
    widget = Mock()
    backend = Mock()
    mode = {"name": "3D 600", "groupId": "general"}
    groups = [{"id": "general", "label": "Mode"}]
    controller = _make_selection_controller(widget, backend, {"3D 600": mode}, groups)
    backend.loadSetupModeWithRequirementConfirmation.return_value = ["SLM: device not connected"]
    backend.getLastAppliedModeNames.return_value = {}

    assert controller._applyMode("3D 600", source="selection") is True
    assert controller._activeModeMapping() == {}
    assert controller._selectedModeNames == {"general": "3D 600"}
    assert widget.setModeGroups.call_args.args[2] == {"general": "3D 600"}
    controller._showWarnings.assert_called_once()

    # A subsequent refresh (e.g. opening/closing the Manager) must not erase it.
    controller.refreshModes()
    assert widget.setModeGroups.call_args.args[2] == {"general": "3D 600"}


def test_warning_apply_preserves_clean_dependency_selection_in_other_group():
    widget = Mock()
    backend = Mock()
    modes = {
        "Align": {"name": "Align", "groupId": "general"},
        "Camera A": {"name": "Camera A", "groupId": "imaging_path"},
    }
    groups = [
        {"id": "general", "label": "Mode"},
        {"id": "imaging_path", "label": "Imaging path"},
    ]
    controller = _make_selection_controller(widget, backend, modes, groups)
    backend.loadSetupModeWithRequirementConfirmation.return_value = ["Laser: mock fallback"]
    backend.getLastAppliedModeNames.return_value = {"imaging_path": "Camera A"}

    assert controller._applyMode("Align", source="selection") is True
    assert controller._activeModeMapping() == {"imaging_path": "Camera A"}
    assert widget.setModeGroups.call_args.args[2] == {
        "imaging_path": "Camera A", "general": "Align",
    }


def test_failed_apply_restores_prior_selected_preset():
    widget = Mock()
    backend = Mock()
    modes = {
        "Old": {"name": "Old", "groupId": "general"},
        "New": {"name": "New", "groupId": "general"},
    }
    controller = _make_selection_controller(
        widget, backend, modes, [{"id": "general", "label": "Mode"}]
    )
    controller._selectedModeNames = {"general": "Old"}
    backend.loadSetupModeWithRequirementConfirmation.side_effect = RuntimeError("device failed")
    backend.getLastAppliedModeNames.return_value = {}

    controller.modeSelected("New")
    widget.showError.assert_called_once()
    assert widget.setModeGroups.call_args.args[2] == {"general": "Old"}


def test_rename_and_delete_manage_selected_preset_independently_of_clean_status():
    widget = Mock()
    backend = Mock()
    controller = _make_controller(widget, backend)
    controller._selectedModeNames = {"general": "Intermediate"}

    controller._renameActiveMode("Intermediate", "Interm")
    assert controller._selectedModeNames == {"general": "Interm"}
    controller._clearActiveMode("Interm")
    assert controller._selectedModeNames == {"general": "Interm"}
    controller._clearSelectedMode("Interm")
    assert controller._selectedModeNames == {}


def test_update_preview_only_lists_changed_available_components():
    widget = Mock()
    backend = Mock()
    controller = _make_controller(widget, backend)
    saved = {
        "includedComponents": ["Laser", "Scan", "Detector"],
        "state": {
            "Laser": {"power": 25},
            "Scan": {"step": 1},
            "Detector": {"roi": [0, 0, 512, 512]},
        },
    }
    backend.diffModeComponentsStructured.return_value = {
        "Laser": {"changed": True, "lines": ["power: 25 → 30"]},
        "Scan": {"changed": False, "lines": []},
        "Detector": {"changed": True, "lines": ["ROI changed"]},
    }
    preview = controller._buildUpdateSummaries(
        saved,
        {"state": {"Laser": {"power": 30}, "Scan": {"step": 1}}},
        {},
    )
    assert [row["name"] for row in preview] == ["Laser"]
    assert preview[0]["selected"] is True


def test_granular_update_preview_compares_effective_merged_state():
    widget = Mock()
    backend = Mock()
    controller = _make_controller(widget, backend)
    saved = {
        "includedComponents": ["FlipMirror"],
        "state": {"FlipMirror": {"mirrors": {"Plane": 1, "Mode": 0}}},
    }
    # The current group owns only Plane; the sparse runtime snapshot omits
    # the still-saved Mode mirror.  It must not appear as an update difference.
    backend.mergeSetupModeComponentState.return_value = saved["state"]["FlipMirror"]

    def diff(old, new):
        return {"FlipMirror": {
            "changed": old["FlipMirror"] != new["FlipMirror"],
            "lines": [],
        }}

    backend.diffModeComponentsStructured.side_effect = diff
    preview = controller._buildUpdateSummaries(
        saved,
        {"state": {"FlipMirror": {"mirrors": {"Plane": 1}}}},
        {},
        stateScopes={"FlipMirror": {"kind": "items", "items": ["mirror/Plane/state"]}},
    )
    assert preview == []
    backend.mergeSetupModeComponentState.assert_called_once_with(
        "FlipMirror", saved["state"]["FlipMirror"],
        {"mirrors": {"Plane": 1}}, ["mirror/Plane/state"]
    )


def test_manager_new_preset_defaults_to_selected_group_and_no_payload():
    widget = Mock()
    widget.getSelectedModeName.return_value = '3D 600'
    widget.showSaveModeDialog.return_value = {
        'name': 'Sample', 'groupId': 'observation_plane',
        'components': [], 'description': '', 'shortcut': '',
        'captureOptions': {},
    }
    backend = Mock()
    backend.listSetupModes.return_value = ['3D 600']
    backend.listSetupModeGroups.return_value = [
        {'id': 'general', 'label': 'Mode'},
        {'id': 'observation_plane', 'label': 'Observation plane'},
    ]
    backend.getSetupModeComponents.return_value = ['FlipMirror']
    backend.getSetupModeGroupCaptureChoices.return_value = {
        'FlipMirror': {'allowed': True, 'summary': 'All settings'},
    }
    backend.getSetupModeCaptureOptions.return_value = None
    backend.saveSetupMode.return_value = {
        'mode': {'name': 'Sample', 'groupId': 'observation_plane'},
        'warnings': [],
    }
    controller = _make_controller(widget, backend)
    controller._selectedModeNames = {}
    controller.newPreset('observation_plane')
    assert widget.showSaveModeDialog.call_args.kwargs['creation'] is True
    assert widget.showSaveModeDialog.call_args.kwargs['selectedGroupId'] == 'observation_plane'
    backend.saveSetupMode.assert_called_once_with(
        'Sample', componentNames=[], description='', shortcut='',
        captureOptions={}, groupId='observation_plane',
    )
    controller._refreshModeManager.assert_called_once_with('Sample')


@pytest.mark.parametrize('selected_scopes', [None, {'Laser': {'kind': 'items', 'items': ['laser/live']}}])
def test_unified_manager_save_commits_one_draft_without_hardware_apply(selected_scopes):
    widget = Mock()
    backend = Mock()
    controller = _make_controller(widget, backend)
    controller._clearActiveMode = Mock()
    controller._renameActiveMode = Mock()
    controller._normalizeShortcut = lambda value: value
    draft = {
        'name': 'ML Renamed', 'description': 'New description',
        'shortcut': 'Ctrl+8', 'requires': {'observation_plane': 'Sample'},
        'includedComponents': ['Laser'],
        'itemValues': [{'componentName': 'Laser', 'itemId': 'laser/live', 'value': {'488': 4.5}}],
        'expectedUpdatedAt': '2026-11-26T10:30:00+01:00',
        'expectedRevision': '012345',
    }
    if selected_scopes is not None:
        draft['selectedScopes'] = selected_scopes
    controller.saveManagerPresetDraft('ML', draft)
    backend.saveSetupModePresetEdits.assert_called_once_with(
        'ML', name='ML Renamed', description='New description',
        shortcut='Ctrl+8', requires={'observation_plane': 'Sample'},
        includedComponents=['Laser'], itemValues=draft['itemValues'],
        selectedScopes=selected_scopes,
        expectedUpdatedAt=draft['expectedUpdatedAt'],
        expectedRevision=draft['expectedRevision'],
    )
    widget.finishManagerDraft.assert_called_once_with()
    controller._clearActiveMode.assert_called_once_with('ML')
    controller._renameActiveMode.assert_called_once_with('ML', 'ML Renamed')
    controller._refreshModeManager.assert_called_once_with('ML Renamed')


def test_unified_manager_save_error_preserves_draft_for_retry():
    widget = Mock()
    backend = Mock()
    backend.saveSetupModePresetEdits.side_effect = ValueError('Invalid required mode')
    controller = _make_controller(widget, backend)
    controller._normalizeShortcut = lambda value: value
    controller.saveManagerPresetDraft('Align', {
        'name': 'Align', 'description': 'Changed', 'shortcut': '',
        'requires': {'observation_plane': 'Missing'},
        'includedComponents': [],
    })
    widget.showError.assert_called_once()
    widget.finishManagerDraft.assert_not_called()
    controller._refreshModeManager.assert_not_called()


def test_update_preview_filters_binding_choices_without_showing_unchanged_components():
    backend = Mock()
    controller = _make_controller(Mock(), backend)
    saved = {'includedComponents': ['Settings', 'Rotator'],
             'state': {'Settings': {'roi1': 1, 'roi2': 2}, 'Rotator': {'angle': 10}}}
    backend.mergeSetupModeComponentState.return_value = {'roi1': 3, 'roi2': 2}
    backend.diffModeComponentsStructured.return_value = {
        'Settings': {'changed': True, 'lines': ['ROI changed']},
        'Rotator': {'changed': False, 'lines': []}}
    backend.getSetupModeCapturedItemIds.return_value = {'roi1'}
    options = {'kind': 'bindings', 'items': [{'id': 'roi1'}, {'id': 'roi2'}]}
    preview = controller._buildUpdateSummaries(saved,
        {'state': {'Settings': {'roi1': 3}, 'Rotator': {'angle': 10}}},
        {'Settings': options, 'Rotator': options},
        stateScopes={'Settings': {'kind': 'items', 'items': ['roi1']}})
    assert [row['name'] for row in preview] == ['Settings']
    assert preview[0]['captureOptions']['items'] == [{'id': 'roi1'}]


def test_update_preview_forwards_original_snapshot_and_keeps_follow_choice():
    backend = Mock()
    controller = _make_controller(Mock(), backend)
    saved = {'includedComponents': ['Settings'], 'state': {'Settings': {'roi': {
        'kind': 'follow', 'reference': 'Main', 'fallback': [0, 0, 512, 512]}}}}
    raw = {'state': {'Settings': {'roi': [0, 0, 256, 256]}}}
    candidate = {'state': saved['state']}
    scopes = {'Settings': {'kind': 'all'}}
    options = {'Settings': {'kind': 'bindings', 'items': [
        {'id': 'roi', 'kind': 'follow', 'reference': 'Main'}]}}
    backend.getSetupModeCapturedItemIds.return_value = {'roi'}
    backend.diffModeComponentsStructured.return_value = {
        'Settings': {'changed': True, 'lines': ['ROI changed']}}
    preview = controller._buildUpdateSummaries(saved, candidate, options,
        stateScopes=scopes, runtimeSnapshot=raw)
    backend.diffModeComponentsStructured.assert_called_once_with(
        saved['state'], candidate['state'], runtimeStateByComponent=raw['state'],
        stateScopes=scopes)
    assert preview[0]['captureOptions'] == options['Settings']
    assert preview[0]['selected']


@pytest.mark.parametrize('proceed', [False, True])
def test_interactive_failed_requirement_is_a_decision_not_a_generic_warning(proceed):
    from types import SimpleNamespace
    widget, backend = Mock(), Mock()
    modes = {
        'Old': {'name': 'Old', 'groupId': 'general'},
        'New': {'name': 'New', 'groupId': 'general'},
        'Path': {'name': 'Path', 'groupId': 'path'},
    }
    groups = [{'id': 'general', 'label': 'Mode'}, {'id': 'path', 'label': 'Path'}]
    controller = _make_selection_controller(widget, backend, modes, groups)
    controller._selectedModeNames = {'general': 'Old'}
    controller._activeModeNames = {'general': 'Old', 'path': 'Path'}
    widget.confirmRequiredSetupModeFailure.return_value = (proceed, True)
    failure = 'Failed to apply "Leica": refused move'
    prefix = 'Required setup mode "Path": '
    blocked = 'Setup mode "New" was not applied because required preset "Path" failed: Leica.'
    continued = 'Setup mode "New" was attempted with unsatisfied requirements: Path. It is not verified.'

    def load(name, confirm):
        assert name == 'New'
        answer = confirm(name, 'Path', SimpleNamespace(warnings=[failure], failedComponents=['Leica'],
            failures=[{'key': ('Leica', '', '', 'refused move'), 'message': failure}]))
        assert answer is proceed
        backend.getLastSetupModeLoadResult.return_value = {
            'blocked': not proceed, 'blockedBy': None if proceed else 'Path',
            'blockingNotice': None if proceed else blocked,
            'attemptedPresets': ['Path', 'New'] if proceed else ['Path'],
            'appliedPresets': ['New'] if proceed else [],
            'requestedSucceeded': proceed, 'overrideNotice': continued if proceed else None,
        }
        backend.getLastAppliedModeNames.return_value = {} if proceed else {'general': 'Old'}
        return [prefix + failure, continued if proceed else blocked]

    backend.loadSetupModeWithRequirementConfirmation.side_effect = load
    assert controller._applyMode('New', source='selection') is proceed
    widget.confirmRequiredSetupModeFailure.assert_called_once_with('New', 'Path', [failure], ['Leica'])
    assert controller._selectedModeNames == {'general': 'New' if proceed else 'Old', 'path': 'Path'}
    assert controller._activeModeMapping() == ({} if proceed else {'general': 'Old'})
    controller._showWarnings.assert_not_called()
    assert bool(controller._safetySettings.get('suppressedRequirementFailures')) is proceed



def test_required_failure_acknowledgement_is_scoped_and_retries():
    from types import SimpleNamespace
    widget, backend = Mock(), Mock()
    modes = {name: {'name': name, 'groupId': 'general'} for name in ('New', 'Other')}
    modes['Path'] = {'name': 'Path', 'groupId': 'path'}
    controller = _make_selection_controller(widget, backend, modes, [
        {'id': 'general', 'label': 'Mode'}, {'id': 'path', 'label': 'Path'}])
    widget.confirmRequiredSetupModeFailure.return_value = (True, True)
    failures = [{'key': ('Laser', '488', 'live_power', 'device_unavailable'),
                 'message': 'detail A'}]
    attempts = []

    def load(name, confirm):
        attempts.append(name)
        assert confirm(name, 'Path', SimpleNamespace(failures=failures, failedComponents=['Laser']))
        backend.getLastSetupModeLoadResult.return_value = {
            'blocked': False, 'attemptedPresets': ['Path', name],
            'appliedPresets': [name], 'requestedSucceeded': True,
            'overrideNotice': 'unsatisfied requirements',
        }
        return ['Required setup mode "Path": ' + f['message'] for f in failures] + ['unsatisfied requirements']

    backend.loadSetupModeWithRequirementConfirmation.side_effect = load
    backend.getLastAppliedModeNames.return_value = {}
    assert controller._applyMode('New', source='selection')
    failures[0]['message'] = 'detail B'
    assert controller._applyMode('New', source='selection')
    assert widget.confirmRequiredSetupModeFailure.call_count == 1
    failures.append({'key': ('Laser', '640', 'live_power', 'device_unavailable'), 'message': 'new failure'})
    assert controller._applyMode('New', source='selection')
    assert widget.confirmRequiredSetupModeFailure.call_count == 2
    assert controller._applyMode('Other', source='selection')
    assert widget.confirmRequiredSetupModeFailure.call_count == 3
    assert attempts == ['New', 'New', 'New', 'Other']
    controller._showWarnings.assert_not_called()


def test_direct_failure_notices_use_individual_keys():
    widget, backend = Mock(), Mock()
    controller = _make_controller(widget, backend)
    controller._safetySettings = {}
    widget.showWarnings.return_value = True
    failure = {'key': ('Laser', '488', 'live_power', 'device_unavailable'), 'message': 'detail A'}
    controller._showFailureNotices([failure])
    controller._showFailureNotices([dict(failure, message='detail B')])
    assert widget.showWarnings.call_count == 1
    controller._showFailureNotices([dict(failure, key=('Laser', '640', 'live_power', 'device_unavailable'))])
    assert widget.showWarnings.call_count == 2


def test_failed_requested_mode_stays_selected_without_reporting_success():
    widget, backend = Mock(), Mock()
    modes = {name: {'name': name, 'groupId': 'general'} for name in ('Old', 'New')}
    controller = _make_selection_controller(widget, backend, modes, [
        {'id': 'general', 'label': 'Mode'}])
    controller._selectedModeNames = {'general': 'Old'}
    failure = {'key': ('Laser', '488', 'live_power', 'device_unavailable'),
               'message': 'failed', 'preset': 'New'}
    backend.loadSetupModeWithRequirementConfirmation.return_value = ['failed']
    backend.getLastSetupModeLoadResult.return_value = {
        'blocked': False, 'requestedSucceeded': False, 'attemptedPresets': ['New'],
        'appliedPresets': [], 'failures': [failure]}
    backend.getLastAppliedModeNames.return_value = {}
    widget.showWarnings.return_value = True
    assert not controller._applyMode('New', source='selection')
    assert controller._selectedModeNames == {'general': 'New'}
    controller.refreshModes()
    assert controller._selectedModeNames == {'general': 'New'}
    assert controller._activeModeMapping() == {}
    widget.showWarnings.assert_called_once()


def test_suppression_is_session_only_and_reset_clears_all_categories(tmp_path):
    import json
    widget, backend = Mock(), Mock()
    controller = _make_controller(widget, backend)
    controller._safetySettingsPath = str(tmp_path / 'safety.json')
    keys = ('suppressedWarnings', 'suppressedFailures', 'suppressedRequirementFailures')
    controller._safetySettings = dict(controller.defaultSafetySettings)
    controller._safetySettings.update({key: ['example'] for key in keys})
    controller._saveSafetySettings()
    persisted = json.loads((tmp_path / 'safety.json').read_text())
    assert not any(key in persisted for key in keys)
    assert all(controller._loadSafetySettings()[key] == [] for key in keys)
    widget.showSafetySettingsDialog.return_value = {'clearSuppressedWarnings': True}
    controller.editSafetySettings()
    assert all(controller._safetySettings[key] == [] for key in keys)
