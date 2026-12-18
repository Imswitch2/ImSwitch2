import json
import os
import re
import traceback

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.model.errortext import describeError
from imswitch.imcommon.model import dirtools
from imswitch.imcontrol.model import configfiletools
from imswitch.imcontrol.model.workflows.smart_mode_workflow import (
    normalize_smart_mode_enabled_config,
    normalize_smart_mode_policy_config,
    normalize_smart_mode_role_config,
    validate_smart_mode_config,
)
from ..basecontrollers import ImConWidgetController
from ..setup_mode_bindings import scopeCaptureOptions

# Key under which the applied presets are saved with every recording.
_attrCategory = 'SetupMode'
_lastAppliedAttr = 'LastApplied'


class SetupModesController(ImConWidgetController):
    """UI controller for the compact setup modes widget."""

    defaultSafetySettings = {
        "warnAboveLaserPowerThreshold": True,
        "laserPowerThresholdMw": 50.0,
        "confirmHighPowerShortcutApply": True,
        "suppressedWarnings": [],
        "suppressedFailures": [],
        "suppressedRequirementFailures": [],
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self._setupModeController = None
        self._shortcutManager = None
        self._shortcutsMenu = None
        self._mainWindow = None
        self._smartModeService = None
        self._registeredModeActionIds = set()
        self._activeModeNames = {}
        # UI selection is distinct from clean hardware application: an apply
        # with warnings must remain selectable/updatable without being marked
        # as cleanly applied in the backend.
        self._selectedModeNames = {}
        self._slmHostBridge = None
        # No timer or SLM subscription is needed on setups without SLMs.
        self._slmStateRefreshTimer = None
        self._slmStructureChanged = False
        self._slmUploadNeedsVerification = False
        # Compatibility alias for the default/general group.
        self._activeModeName = None
        self._safetySettingsPath = os.path.join(
            dirtools.UserFileDirs.Root, "imcontrol_setup_mode_settings.json"
        )
        self._safetySettings = self._loadSafetySettings()

        self._widget.setBackendAvailable(False)
        self._widget.sigModeSelected.connect(self.modeSelected)
        if hasattr(self._widget, 'sigGroupModeSelected'):
            self._widget.sigGroupModeSelected.connect(self.groupModeSelected)
        self._widget.sigReloadMode.connect(self.reloadSelectedMode)
        if hasattr(self._widget, 'sigGroupReloadMode'):
            self._widget.sigGroupReloadMode.connect(self.reloadGroupMode)
        if hasattr(self._widget, 'sigGroupUpdateMode'):
            self._widget.sigGroupUpdateMode.connect(self.updateGroupMode)
        self._widget.sigInspectModes.connect(self.inspectModes)
        self._widget.sigManagerLoadMode.connect(self.loadModeFromManager)
        self._widget.sigManagerSaveDraft.connect(self.saveManagerPresetDraft)
        self._widget.sigManagerUpdateMode.connect(self._updateModeByName)
        self._widget.sigManagerComponentsMode.connect(self.editModeComponents)
        self._widget.sigManagerEditDescription.connect(self.editDescriptionByName)
        self._widget.sigManagerRenameMode.connect(self.renameModeByName)
        self._widget.sigManagerDuplicateMode.connect(self.duplicateModeByName)
        self._widget.sigManagerSetShortcut.connect(self.setShortcutByName)
        self._widget.sigManagerDeleteMode.connect(self.deleteModeByName)
        if hasattr(self._widget, 'sigManagerMoveModeGroup'):
            self._widget.sigManagerMoveModeGroup.connect(self.moveModeToGroup)
        if hasattr(self._widget, 'sigManagerCreateGroup'):
            self._widget.sigManagerCreateGroup.connect(self.createGroup)
            self._widget.sigManagerRenameGroup.connect(self.renameGroup)
            self._widget.sigManagerMoveGroup.connect(self.moveGroup)
            self._widget.sigManagerSetGroupVisible.connect(self.setGroupVisible)
            self._widget.sigManagerDeleteGroup.connect(self.deleteGroup)
            if hasattr(self._widget, 'sigManagerEditGroupControls'):
                self._widget.sigManagerEditGroupControls.connect(self.editGroupControls)
        if hasattr(self._widget, 'sigManagerEditRequirements'):
            self._widget.sigManagerEditRequirements.connect(self.editModeRequirements)
        if hasattr(self._widget, 'sigManagerEditControlValue'):
            self._widget.sigManagerEditControlValue.connect(self.editModeControlValue)
        self._widget.sigUpdateMode.connect(self.updateCurrentMode)
        self._widget.sigSaveAsMode.connect(self.saveModeAs)
        self._widget.sigNewMode.connect(self.newPreset)
        self._widget.sigManagerNewMode.connect(self.newPreset)
        self._widget.sigRenameMode.connect(self.renameMode)
        self._widget.sigDuplicateMode.connect(self.duplicateMode)
        self._widget.sigSetShortcut.connect(self.setShortcut)
        self._widget.sigSafetySettings.connect(self.editSafetySettings)
        self._widget.sigSmartMicroscopyRoles.connect(self.editSmartMicroscopyRoles)
        self._widget.sigDeleteMode.connect(self.deleteMode)
        self._widget.sigRevealFolder.connect(self.revealModesFolder)

    def setSlmHostBridge(self, bridge):
        """Observe SLM changes without taking ownership or reapplying modes."""
        previous = self._slmHostBridge
        if previous is bridge:
            return
        if previous is not None:
            try:
                previous.sigStateChanged.disconnect(self._onSlmStateChanged)
            except (RuntimeError, TypeError):
                pass
        self._slmHostBridge = bridge
        self._slmUploadNeedsVerification = False
        if self._slmStateRefreshTimer is not None:
            self._slmStateRefreshTimer.stop()
        if bridge is not None:
            if self._slmStateRefreshTimer is None:
                self._slmStateRefreshTimer = QtCore.QTimer(self._widget)
                self._slmStateRefreshTimer.setSingleShot(True)
                self._slmStateRefreshTimer.timeout.connect(self._refreshForSlmChange)
            self._slmUploadNeedsVerification = bridge.has_upload_errors()
            bridge.sigStateChanged.connect(self._onSlmStateChanged)
            self._slmStructureChanged = True
            if not self._slmStateRefreshTimer.isActive():
                self._slmStateRefreshTimer.start(120)

    def _onSlmStateChanged(self, event):
        if self._setupModeController is None:
            return
        kind = getattr(event, 'kind', None)
        # Frame publication normally does not change controlled settings.
        # An earlier upload failure is the exception: SLMCore publishes the
        # next frame *before* attempting the upload, so recheck the result on
        # the deferred timer, without rebuilding preset descriptions.
        if kind == 'frame' and not self._slmUploadNeedsVerification:
            return
        if kind == 'upload_failed':
            self._slmUploadNeedsVerification = True
        if kind in ('session_added', 'session_removed', 'observation_plane_catalog'):
            self._slmStructureChanged = True
        elif kind not in (
            'section', 'parameters', 'configuration', 'measurement_plane',
            'control_mode', 'upload_failed', 'parameter_error', 'frame',
        ):
            return
        if not self._slmStructureChanged and not self._selectedModeNames:
            return
        # Coalesce a burst without postponing the refresh indefinitely when
        # section synchronization events continue arriving during computation.
        if not self._slmStateRefreshTimer.isActive():
            self._slmStateRefreshTimer.start(120)

    def _refreshForSlmChange(self):
        if self._setupModeController is None:
            return
        if self._slmStructureChanged:
            self._slmStructureChanged = False
            self.refreshModes()
            # Catalog changes also affect the Manager's enum choices. Its
            # existing update method deliberately preserves an active draft.
            selected_manager = getattr(self._widget, 'getSetupModeManagerSelectedName', None)
            if callable(selected_manager):
                name = selected_manager()
                if name is not None:
                    self._refreshModeManager(name)
            return
        selected = dict(getattr(self, '_selectedModeNames', {}))
        if not selected:
            return
        statuses = self._selectionStatuses(selected)
        if self._slmUploadNeedsVerification and self._slmHostBridge is not None:
            self._slmUploadNeedsVerification = self._slmHostBridge.has_upload_errors()
        update = getattr(self._widget, 'setModeStatuses', None)
        if callable(update):
            update(statuses, selectedNames=selected,
                   activeNames=self._activeModeMapping())
        else:
            # Compatibility with older or nonstandard Setup Modes widgets.
            self.refreshModes()

    def setSetupModeController(self, setupModeController):
        self._setupModeController = setupModeController
        self._widget.setBackendAvailable(True)
        self.refreshModes()

    def setShortcutManager(self, shortcutManager, shortcutsMenu, mainWindow):
        """Inject the ShortcutManager for routing mode shortcuts (Phase 3d).
        
        Args:
            shortcutManager: The unified ShortcutManager instance
            shortcutsMenu: The &Shortcuts menu for adding mode actions
            mainWindow: The main window for Application-scoped shortcuts
        """
        self._shortcutManager = shortcutManager
        self._shortcutsMenu = shortcutsMenu
        self._mainWindow = mainWindow
        # The modes are listed when the backend is set, which at startup is
        # before the manager exists: register their shortcuts now, or a saved
        # mode's key does nothing until the list is next refreshed.
        pending = self.__dict__.get('_pendingShortcutSummaries')
        if pending is not None:
            self._rebuildShortcuts(pending)

    def setSmartModeService(self, smartModeService):
        """Inject the live smart-microscopy mode service."""
        self._smartModeService = smartModeService

    def closeEvent(self):
        self.setSlmHostBridge(None)
        self._clearShortcuts()

    def refreshModes(self, selectedName=None):
        # Every change of the applied presets ends in a refresh of the panel.
        self._publishLastAppliedModes()
        if self._setupModeController is None:
            self._widget.setBackendAvailable(False)
            self._widget.setModes([])
            return

        try:
            groups = self._setupModeController.listSetupModeGroups()
            modeNames = self._setupModeController.listSetupModes()
            summaries = []
            for modeName in modeNames:
                try:
                    summaries.append(self._makeModeSummary(
                        self._setupModeController.getSetupMode(modeName)
                    ))
                except Exception:
                    self._logger.error(f'Failed to read setup mode "{modeName}"')
                    self._logger.error(traceback.format_exc())

            # Preserve the user's selection independently of the backend's
            # clean-apply markers.  A preset can have applied partially (for
            # example with disconnected hardware) and should still be shown
            # and available to Update.  Cleanly applied presets remain the
            # fallback for groups without an explicit UI selection.
            selectedNames = dict(getattr(self, '_selectedModeNames', {}))
            for groupId, modeName in self._activeModeMapping().items():
                selectedNames.setdefault(groupId, modeName)
            if selectedName:
                selectedMode = next(
                    (summary for summary in summaries if summary.get("name") == selectedName),
                    None,
                )
                if selectedMode:
                    selectedNames[selectedMode.get("groupId", "general")] = selectedName

            namesByGroup = {
                (summary.get('groupId', 'general'), summary['name'])
                for summary in summaries
            }
            selectedNames = {
                groupId: name for groupId, name in selectedNames.items()
                if (groupId, name) in namesByGroup
            }
            self._selectedModeNames = dict(selectedNames)

            statuses = self._selectionStatuses(selectedNames)
            self._widget.setBackendAvailable(True)
            if hasattr(self._widget, 'setModeGroups'):
                self._widget.setModeGroups(groups, summaries, selectedNames,
                                           statuses=statuses)
            else:
                self._widget.setModes(summaries, selectedName)
            self._rebuildShortcuts(summaries)
        except Exception as e:
            self._logger.error("Failed to refresh setup modes")
            self._logger.error(traceback.format_exc())
            self._widget.showError("Setup modes", f"Could not refresh setup modes: {e}")

    def modeSelected(self, modeName):
        if not modeName:
            return

        if not self._applyMode(modeName, source="selection"):
            self.refreshModes()

    def groupModeSelected(self, groupId, modeName):
        # ``groupId`` is carried by the widget for clarity, but the saved mode
        # remains authoritative about which group it belongs to.
        self.modeSelected(modeName)

    def reloadSelectedMode(self):
        modeName = self._widget.getSelectedModeName()
        if not modeName:
            return

        if not self._applyMode(modeName, source="reload"):
            self.refreshModes()

    def reloadGroupMode(self, groupId):
        modeName = self._widget.getSelectedModeName(groupId)
        if not modeName:
            return
        if not self._applyMode(modeName, source="reload"):
            self.refreshModes()

    def inspectModes(self):
        if self._setupModeController is None:
            return

        modeDetails = self._collectModeDetails()
        if modeDetails is None:
            return

        self._widget.showSetupModeManagerDialog(
            modeDetails,
            groups=self._setupModeController.listSetupModeGroups(),
            selectedName=self._widget.getSelectedModeName(),
            activeNames=self._activeModeMapping(),
            statuses=self._selectionStatuses(getattr(self, '_selectedModeNames', {})),
            selectedNames=dict(getattr(self, '_selectedModeNames', {})),
        )

    def _collectModeDetails(self):
        if self._setupModeController is None:
            return []

        try:
            return [
                self._makeInspectModeDetails(
                    self._setupModeController.getSetupMode(modeName)
                )
                for modeName in self._setupModeController.listSetupModes()
            ]
        except Exception as e:
            self._logger.error("Failed to inspect setup modes")
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Setup modes", f"Could not inspect setup modes: {e}"
            )
            return None

    def _refreshModeManager(self, selectedName=None):
        modeDetails = self._collectModeDetails()
        if modeDetails is None:
            return
        self._widget.updateSetupModeManager(
            modeDetails,
            groups=self._setupModeController.listSetupModeGroups(),
            selectedName=selectedName,
            activeNames=self._activeModeMapping(),
            statuses=self._selectionStatuses(getattr(self, '_selectedModeNames', {})),
            selectedNames=dict(getattr(self, '_selectedModeNames', {})),
        )

    def loadModeFromManager(self, modeName):
        if not modeName:
            return
        self._applyMode(modeName, source="manager")

    def saveManagerPresetDraft(self, modeName, draft):
        """Commit all local edits through one backend validation/write path."""
        if not self._setupModeController or not modeName:
            return
        newName = str(draft.get('name') or '').strip()
        shortcut = self._normalizeShortcut(draft.get('shortcut'))
        if not newName:
            self._widget.showError('Save preset', 'Preset name cannot be empty.')
            return
        if not self._ensureShortcutAvailable(shortcut, modeName):
            return
        if (newName != modeName and getattr(self, '_setupInfo', None) is not None
                and self._summarizeSmartModeRoles(modeName)):
            self._widget.showError(
                'Rename preset',
                'This preset is used by Smart Microscopy workflows. Remove or reassign '
                'those global roles first, then rename the preset. The role mappings '
                'are stored separately and are not part of this draft.',
            )
            return
        try:
            saved = self._setupModeController.saveSetupModePresetEdits(
                modeName,
                name=newName,
                description=draft.get('description', ''),
                shortcut=shortcut,
                requires=draft.get('requires') or {},
                includedComponents=draft.get('includedComponents') or [],
                itemValues=draft.get('itemValues') or [],
                selectedScopes=draft.get('selectedScopes'),
                expectedUpdatedAt=draft.get('expectedUpdatedAt'),
                expectedRevision=draft.get('expectedRevision'),
            )
        except Exception as exc:
            self._logger.error('Could not save manager draft for %s', modeName)
            self._logger.error(traceback.format_exc())
            self._widget.showError('Save preset changes', describeError(exc, 'Save preset changes'))
            return
        self._clearActiveMode(modeName)
        if newName != modeName:
            self._renameActiveMode(modeName, newName)
        self._widget.finishManagerDraft()
        self.refreshModes(newName)
        self._refreshModeManager(newName)

    def editModeComponents(self, modeName):
        if not modeName or self._setupModeController is None:
            return
        mode = self._getMode(modeName)
        if not mode:
            return
        state = mode.get('state') or {}
        groupId = mode.get('groupId', 'general')
        try:
            choices = self._setupModeController.getSetupModeGroupCaptureChoices(groupId)
        except Exception as exc:
            self._widget.showError('Edit preset controls', describeError(exc, 'Edit preset controls'))
            return
        allNames = list(dict.fromkeys(list(choices) + list(state)))
        owned = self._setupModeController.getSetupModeGroupOwnership(groupId)
        explicit = self._setupModeController.isSetupModeGroupOwnershipExplicit(groupId)
        components = []
        for name in allNames:
            entry = dict(choices.get(name) or {})
            entry.update(name=name, label=self._componentLabel(name), saved=name in state)
            if name not in choices:
                allowed = name in state and (not explicit or name in owned)
                entry.update(
                    allowed=allowed,
                    summary='Saved but unavailable',
                    reason='' if allowed else 'Outside group controls or unavailable',
                )
            components.append(entry)
        selected = self._widget.showModeComponentsDialog(
            modeName, components, self._includedComponentsForMode(mode)
        )
        if selected is None:
            return
        try:
            result = self._setupModeController.setSetupModePresetComponents(
                modeName, selected
            )
        except Exception as exc:
            self._logger.error('Failed to edit preset controls for %s', modeName)
            self._logger.error(traceback.format_exc())
            self._widget.showError('Edit preset controls', describeError(exc, 'Edit preset controls'))
            return
        self.refreshModes(self._widget.getSelectedModeName())
        self._refreshModeManager(modeName)
        if result.get('warnings'):
            self._showWarnings('Some settings could not be captured', result['warnings'])

    def editDescriptionByName(self, modeName):
        if not modeName or self._setupModeController is None:
            return

        mode = self._getMode(modeName)
        if not mode:
            return

        description = self._widget.showDescriptionDialog(
            modeName, mode.get("description", "")
        )
        if description is None or description == mode.get("description", ""):
            return

        mainSelection = self._widget.getSelectedModeName()
        try:
            self._setupModeController.updateSetupModeMetadata(
                modeName, description=description
            )
        except Exception as e:
            self._logger.error(
                f'Failed to update description for setup mode "{modeName}"'
            )
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Edit description", f"Could not update description: {e}"
            )
            return

        self.refreshModes(mainSelection)
        self._refreshModeManager(modeName)

    def newPreset(self, groupId='general'):
        """Create from current values (or empty), never copy another preset."""
        return self.saveModeAs(groupId=groupId, creation=True)

    def saveModeAs(self, *, groupId=None, creation=False):
        if self._setupModeController is None:
            return
        try:
            components = self._setupModeController.getSetupModeComponents()
            groups = self._setupModeController.listSetupModeGroups()
            groupChoices = {
                group['id']: self._setupModeController.getSetupModeGroupCaptureChoices(group['id'])
                for group in groups
            }
        except Exception as exc:
            self._logger.error('Failed to prepare preset creation')
            self._logger.error(traceback.format_exc())
            self._widget.showError('Setup modes', describeError(exc, 'Setup modes'))
            return

        selectedName = None if creation else self._widget.getSelectedModeName()
        selectedMode = self._getMode(selectedName) if selectedName else {}
        selectedGroupId = groupId or selectedMode.get('groupId', 'general')
        selectedComponents = (
            [] if creation else
            (self._includedComponentsForMode(selectedMode) if selectedMode else components)
        )
        captureOptions = {}
        for name in components:
            options = self._setupModeController.getSetupModeCaptureOptions(
                name, None
            )
            if options:
                captureOptions[name] = options
        result = self._widget.showSaveModeDialog(
            '' if creation else (self._uniqueCopyName(selectedName) if selectedName else ''),
            '' if creation else selectedMode.get('description', ''),
            '' if creation else selectedMode.get('shortcut', ''),
            components, selectedComponents,
            componentCaptureOptions=captureOptions, groups=groups,
            selectedGroupId=selectedGroupId, groupChoices=groupChoices,
            creation=creation,
        )
        if result is None:
            return
        modeName = result['name']
        if self._modeExists(modeName):
            if creation:
                self._widget.showError(
                    'New preset', f'A preset named "{modeName}" already exists. Choose a new name.'
                )
                return
            if not self._widget.askOverwriteMode(modeName):
                return
        shortcut = self._normalizeShortcut(result.get('shortcut'))
        if not self._ensureShortcutAvailable(shortcut, modeName):
            return
        try:
            saved = self._setupModeController.saveSetupMode(
                modeName, componentNames=result['components'],
                description=result.get('description', ''), shortcut=shortcut or '',
                captureOptions=result.get('captureOptions'),
                groupId=result.get('groupId', 'general'),
            )
        except Exception as exc:
            self._logger.error('Failed to save setup mode %s', modeName)
            self._logger.error(traceback.format_exc())
            self._widget.showError('Save setup mode', describeError(exc, 'Save setup mode'))
            return
        self._setActiveMode(modeName, saved.get('mode'))
        self.refreshModes(modeName)
        self._refreshModeManager(modeName)
        if saved.get('warnings'):
            self._showWarnings('Setup mode saved with warnings', saved['warnings'])

    def updateCurrentMode(self):
        self._updateModeByName(self._widget.getSelectedModeName())

    def updateGroupMode(self, groupId):
        self._updateModeByName(self._widget.getSelectedModeName(groupId))

    def _updateModeByName(self, modeName):
        if not modeName or self._setupModeController is None:
            return

        savedMode = self._getMode(modeName)
        if not savedMode:
            return

        savedState = savedMode.get("state") or {}
        groupId = savedMode.get("groupId", "general")
        stateScopes = self._setupModeController.getSetupModeUpdateScopes(modeName)
        componentNames = list(stateScopes)
        if not componentNames:
            self._widget.showWarnings(
                "Update setup mode",
                [f'Setup mode "{modeName}" has no included components.']
            )
            return

        # Capture canonical runtime state exactly once. Everything shown in the
        # dialog and eventually written is derived from this immutable snapshot.
        try:
            runtimeSnapshot = self._setupModeController.snapshotSetupModeRuntimeState(
                componentNames
            )
            captureOptions = {
                componentName: self._setupModeController.getSetupModeUpdateCaptureOptions(
                    componentName, savedState.get(componentName)
                )
                for componentName in componentNames
            }
            candidateSnapshot = self._setupModeController.prepareSetupModeStateSnapshot(
                runtimeSnapshot,
                captureOptions=captureOptions,
                previousStateByComponent=savedState,
                stateScopes=stateScopes,
            )
        except Exception as e:
            self._logger.error(f'Failed to snapshot setup mode update "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Update setup mode", f"Could not snapshot current state: {e}"
            )
            return

        summaries = self._buildUpdateSummaries(
            savedMode, candidateSnapshot, captureOptions, stateScopes=stateScopes,
            runtimeSnapshot=runtimeSnapshot,
        )
        warnings = candidateSnapshot.get("warnings") or []
        result = self._widget.showUpdateModeDialog(modeName, summaries, warnings)
        if result is None:
            return

        selectedComponents = set(result.get('components') or [])
        selectedParts = result.get('selectedParts') or {}
        finalCaptureOptions = dict(captureOptions)
        finalCaptureOptions.update(result.get('captureOptions') or {})

        try:
            # Re-adapt the *same* canonical snapshot if the user changed a
            # binding policy in the dialog. This performs no hardware I/O.
            finalCandidate = self._setupModeController.prepareSetupModeStateSnapshot(
                runtimeSnapshot,
                captureOptions=finalCaptureOptions,
                previousStateByComponent=savedState,
                stateScopes=stateScopes,
            )
            finalState = dict(savedState)
            candidateState = finalCandidate.get('state') or {}
            for componentName in componentNames:
                if componentName not in selectedComponents:
                    continue
                if componentName not in candidateState:
                    continue
                finalState[componentName] = (
                    self._setupModeController.mergeSetupModeComponentState(
                        componentName,
                        savedState.get(componentName),
                        candidateState[componentName],
                        selectedParts.get(componentName)
                        if componentName in selectedParts
                        else (
                            list(stateScopes.get(componentName, {}).get("items") or [])
                            if stateScopes.get(componentName, {}).get("kind") == "items"
                            else None
                        ),
                    )
                )

            saveResult = self._setupModeController.saveSetupModeFromState(
                modeName,
                finalState,
                includedComponents=componentNames,
                description=None,
                shortcut=None,
                groupId=savedMode.get("groupId", "general"),
                selectedScopes=stateScopes,
            )
        except Exception as e:
            self._logger.error(f'Failed to update setup mode "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Update setup mode", f"Could not update setup mode: {e}"
            )
            return

        self._setActiveMode(modeName, savedMode)
        self.refreshModes(modeName)
        saveWarnings = list(finalCandidate.get('warnings') or [])
        saveWarnings.extend(saveResult.get('warnings') or [])
        if saveWarnings:
            # Keep ordering while avoiding duplicate snapshot/preparation warnings.
            self._showWarnings(
                "Setup mode updated with warnings", list(dict.fromkeys(saveWarnings))
            )

    def renameMode(self):
        self.renameModeByName(self._widget.getSelectedModeName())

    def renameModeByName(self, modeName):
        if not modeName or self._setupModeController is None:
            return

        newName = self._widget.showNameDialog("Rename setup mode", "New name:", modeName)
        if not newName or newName == modeName:
            return

        if self._modeExists(newName):
            self._widget.showWarnings(
                "Rename setup mode",
                [f'Setup mode "{newName}" already exists.']
            )
            return

        mainSelection = self._widget.getSelectedModeName()
        try:
            self._setupModeController.renameSetupMode(modeName, newName)
        except Exception as e:
            self._logger.error(f'Failed to rename setup mode "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError("Rename setup mode", f"Could not rename setup mode: {e}")
            return

        self._renameActiveMode(modeName, newName)
        if mainSelection == modeName:
            mainSelection = newName
        self.refreshModes(mainSelection)
        self._refreshModeManager(newName)

    def duplicateMode(self):
        self.duplicateModeByName(self._widget.getSelectedModeName())

    def duplicateModeByName(self, modeName):
        if not modeName or self._setupModeController is None:
            return

        suggestedName = self._uniqueCopyName(modeName)
        newName = self._widget.showNameDialog(
            "Duplicate setup mode", "New mode name:", suggestedName
        )
        if not newName:
            return

        if self._modeExists(newName):
            self._widget.showWarnings(
                "Duplicate setup mode",
                [f'Setup mode "{newName}" already exists.']
            )
            return

        mainSelection = self._widget.getSelectedModeName()
        try:
            self._setupModeController.duplicateSetupMode(
                modeName, newName, shortcut=""
            )
        except Exception as e:
            self._logger.error(f'Failed to duplicate setup mode "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError("Duplicate setup mode", f"Could not duplicate setup mode: {e}")
            return

        self.refreshModes(mainSelection)
        self._refreshModeManager(newName)

    def setShortcut(self):
        self.setShortcutByName(self._widget.getSelectedModeName())

    def setShortcutByName(self, modeName):
        if not modeName or self._setupModeController is None:
            return

        mode = self._getMode(modeName)
        shortcut = self._widget.showShortcutDialog(modeName, mode.get("shortcut", ""))
        if shortcut is None:
            return

        shortcut = self._normalizeShortcut(shortcut)
        if not self._ensureShortcutAvailable(shortcut, modeName):
            return

        mainSelection = self._widget.getSelectedModeName()
        try:
            self._setupModeController.updateSetupModeMetadata(
                modeName, shortcut=shortcut or ""
            )
        except Exception as e:
            self._logger.error(f'Failed to update shortcut for setup mode "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError("Set shortcut", f"Could not update shortcut: {e}")
            return

        self.refreshModes(mainSelection)
        self._refreshModeManager(modeName)

    def editSafetySettings(self):
        result = self._widget.showSafetySettingsDialog(self._safetySettings)
        if result is None:
            return

        suppression = {key: list(self._safetySettings.get(key, []) or [])
                       for key in ('suppressedWarnings', 'suppressedFailures',
                                   'suppressedRequirementFailures')}
        self._safetySettings = dict(self.defaultSafetySettings)
        self._safetySettings.update(result)
        clear = self._safetySettings.pop("clearSuppressedWarnings", False)
        self._safetySettings.update({key: [] if clear else values
                                     for key, values in suppression.items()})
        self._saveSafetySettings()

    def editSmartMicroscopyRoles(self):
        """Edit smart microscopy role-to-mode mappings via dialog."""
        if self._setupModeController is None:
            self._widget.showError(
                "Smart microscopy roles",
                "Setup mode controller is not available."
            )
            return

        try:
            workflowNames = self._buildWorkflowNames()
            availableModes = self._setupModeController.listSetupModes()
            currentConfig = self._getCurrentSmartModeConfig()
        except Exception as e:
            self._logger.error("Failed to prepare smart microscopy roles dialog")
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Smart microscopy roles",
                f"Could not load current configuration: {e}"
            )
            return

        result = self._widget.showSmartMicroscopyRolesDialog(
            workflowNames, availableModes, currentConfig
        )
        if result is None:
            return

        validationProblems = self._validateSmartModeConfig(result, availableModes)
        if validationProblems:
            self._widget.showWarnings(
                "Smart microscopy roles validation",
                validationProblems
            )

        try:
            self._applySmartModeConfig(result)
        except Exception as e:
            self._logger.error("Failed to save smart microscopy roles")
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Smart microscopy roles",
                f"Could not save configuration: {e}"
            )
            return

        self._widget.showInformation(
            "Smart microscopy roles",
            "Smart microscopy role configuration saved successfully."
        )
        self.refreshModes(self._widget.getSelectedModeName())
        self._refreshModeManager(self._widget.getSetupModeManagerSelectedName())

    def deleteMode(self):
        self.deleteModeByName(self._widget.getSelectedModeName())

    def deleteModeByName(self, modeName):
        if not modeName or self._setupModeController is None:
            return

        if not self._widget.askDeleteMode(modeName):
            return

        mainSelection = self._widget.getSelectedModeName()
        try:
            self._setupModeController.deleteSetupMode(modeName)
        except Exception as e:
            self._logger.error(f'Failed to delete setup mode "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError("Delete setup mode", f"Could not delete setup mode: {e}")
            return

        self._clearActiveMode(modeName)
        self._clearSelectedMode(modeName)
        if mainSelection == modeName:
            mainSelection = self._activeModeName
        self.refreshModes(mainSelection)
        self._refreshModeManager(None)

    def revealModesFolder(self):
        if self._setupModeController is None:
            return

        try:
            folder = self._setupModeController.getSetupModeStorageDir()
            opened = QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder))
            if not opened:
                self._widget.showInformation("Setup modes folder", folder)
        except Exception as e:
            self._logger.error("Failed to open setup mode folder")
            self._logger.error(traceback.format_exc())
            self._widget.showError("Setup modes folder", f"Could not open folder: {e}")

    def _applyMode(self, modeName, source):
        if self._setupModeController is None:
            return False

        mode = self._getMode(modeName)
        if not mode:
            return False

        # Obtain hazards via getModeHazards delegator
        from ..basecontrollers import ComponentStateApplyMode
        
        thresholdMw = self._asFloat(
            self._safetySettings.get(
                "laserPowerThresholdMw",
                self.defaultSafetySettings["laserPowerThresholdMw"]
            )
        )
        if thresholdMw is None:
            thresholdMw = self.defaultSafetySettings["laserPowerThresholdMw"]

        context = {
            "laserPowerThresholdMw": thresholdMw,
            "suppressedWarnings": self._safetySettings.get("suppressedWarnings", []),
            "applySource": source,
        }

        hazards = self._setupModeController.getSetupModeHazards(
            modeName,
            ComponentStateApplyMode.SETUP_MODE_APPLY,
            context
        )

        # Filter high-power laser hazards (preserve existing suppression logic)
        highPowerHazards = [
            h for h in hazards
            if h.get("kind") == "high_laser_power"
        ]

        # Apply suppression filtering
        suppressedWarnings = self._safetySettings.get("suppressedWarnings", [])
        unsuppressedHazards = []
        for hazard in highPowerHazards:
            details = hazard.get("details", {})
            componentName = hazard.get("componentName", "Laser")
            laserName = details.get("laserName", "")
            suppressionKey = f"{componentName}:{laserName}:high_power"
            if suppressionKey not in suppressedWarnings:
                unsuppressedHazards.append(hazard)

        # Preserve existing high-power gate logic
        shouldWarnHighPower = (
            unsuppressedHazards
            and self._safetySettings.get("warnAboveLaserPowerThreshold", True)
            and (
                source != "shortcut"
                or self._safetySettings.get("confirmHighPowerShortcutApply", True)
            )
        )

        if shouldWarnHighPower:
            # Convert hazards to old highPowerEntries format for confirmHighPowerApply
            highPowerEntries = []
            for hazard in unsuppressedHazards:
                details = hazard.get("details", {})
                highPowerEntries.append({
                    "laserName": details.get("laserName", ""),
                    "value": details.get("value", 0),
                    "units": details.get("units", "mW"),
                })
            
            if not self._widget.confirmHighPowerApply(modeName, highPowerEntries, thresholdMw):
                return False

        try:
            conflictReader = getattr(self._setupModeController,
                                     'getSetupModeApplyConflicts', None)
            sharedConflicts = (conflictReader(
                modeName, selectedModeNames=getattr(self, '_selectedModeNames', {})
            ) if callable(conflictReader) else [])
            if not isinstance(sharedConflicts, (list, tuple)):
                sharedConflicts = []
        except Exception:
            # Conflict previews are advisory: never interfere with safety
            # confirmation or prevent a valid hardware apply.
            self._logger.error('Failed to analyze shared setup controls')
            self._logger.error(traceback.format_exc())
            sharedConflicts = []

        # Dependency acknowledgements are permissions, separate from ordinary
        # post-application notification suppression. Never pass them to the API.
        acknowledgedWarnings = set()
        confirmedFailures = set()

        def confirmFailure(requestedName, requiredName, outcome):
            failures = outcome.failures
            keys = {(requestedName, requiredName, *f['key']) for f in failures}
            saved = set(self._safetySettings.get('suppressedRequirementFailures', []))
            confirmedFailures.add(requiredName)
            acknowledgedWarnings.update(
                f'Required setup mode "{requiredName}": {f["message"]}' for f in failures)
            if keys and keys <= saved:
                return True
            proceed, remember = self._widget.confirmRequiredSetupModeFailure(
                requestedName, requiredName, [f['message'] for f in failures],
                list(outcome.failedComponents),
            )
            if proceed and remember:
                self._safetySettings['suppressedRequirementFailures'] = list(saved | keys)
            return proceed

        try:
            warnings = self._setupModeController.loadSetupModeWithRequirementConfirmation(
                modeName, confirmFailure)
        except Exception as e:
            self._logger.error(f'Failed to apply setup mode "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError("Apply setup mode", f"Could not apply setup mode: {e}")
            return False

        loadDetailsReader = getattr(self._setupModeController,
                                    'getLastSetupModeLoadResult', None)
        loadDetails = loadDetailsReader() if callable(loadDetailsReader) else None
        # A blocked strict requirement may leave later presets unapplied.
        # Only report override notices for steps actually attempted.
        if isinstance(loadDetails, dict):
            appliedNames = set(loadDetails.get('attemptedPresets', loadDetails.get('appliedPresets')) or [])
            sharedConflicts = [entry for entry in sharedConflicts
                               if entry.get('laterPreset') in appliedNames]
        if (isinstance(loadDetails, dict) and loadDetails.get('blockedBy') in confirmedFailures):
            acknowledgedWarnings.add(loadDetails.get('blockingNotice'))
        if isinstance(loadDetails, dict):
            # Keep the summary in the backend result, but don't show a second
            # dialog for a decision already made (including remembered ones).
            acknowledgedWarnings.add(loadDetails.get('overrideNotice'))
            failures = [f for f in loadDetails.get('failures', [])
                        if f['preset'] not in confirmedFailures]
            acknowledgedWarnings.update(f['message'] for f in failures)
            if failures:
                self._showFailureNotices(failures)
        notices = [warning for warning in warnings if warning not in acknowledgedWarnings]
        notices.extend(entry['message'] for entry in sharedConflicts)
        if notices:
            title = ('Setup mode stopped — other notices'
                     if isinstance(loadDetails, dict) and loadDetails.get('blocked')
                     else 'Setup mode application notices')
            self._showWarnings(title, notices)

        if isinstance(loadDetails, dict):
            if not hasattr(self, '_selectedModeNames'):
                self._selectedModeNames = {}
            for appliedName in loadDetails.get('attemptedPresets', loadDetails.get('appliedPresets')) or []:
                try:
                    appliedMode = self._setupModeController.getSetupMode(appliedName)
                except Exception:
                    continue
                self._selectedModeNames[
                    appliedMode.get('groupId', 'general')
                ] = appliedName
        # The backend map intentionally contains *only cleanly applied* modes.
        # Do not turn a warning-producing apply into a clean active marker just
        # to keep the combo box selected.  UI selection is a separate concern.
        try:
            self._activeModeNames = self._setupModeController.getLastAppliedModeNames()
            self._activeModeName = self._activeModeNames.get('general')
        except Exception:
            # Legacy backends do not expose group-aware clean status.  Avoid
            # claiming a warning-producing apply was fully successful.
            if not warnings and not (isinstance(loadDetails, dict) and loadDetails.get('blocked')):
                self._setActiveMode(modeName, mode)
        if isinstance(loadDetails, dict) and loadDetails.get('blocked'):
            # A failed strict requirement did not load the requested preset.
            # Do not retain the user's provisional combo-box selection.
            self.refreshModes()
            self._refreshModeManager()
            return False

        if not hasattr(self, '_selectedModeNames'):
            self._selectedModeNames = {}
        self._selectedModeNames.update(self._activeModeMapping())
        groupId = mode.get('groupId', 'general')
        self._selectedModeNames[groupId] = modeName
        self.refreshModes(modeName)
        self._refreshModeManager(modeName)
        return not isinstance(loadDetails, dict) or loadDetails.get('requestedSucceeded', True)

    def createGroup(self):
        if self._setupModeController is None:
            return
        label = self._widget.showNameDialog(
            "New setup mode group", "Group name:", ""
        )
        if not label:
            return
        try:
            group = self._setupModeController.createSetupModeGroup(label)
        except Exception as e:
            self._logger.error("Failed to create setup mode group")
            self._logger.error(traceback.format_exc())
            self._widget.showError("Setup mode groups", f"Could not create group: {e}")
            return
        self.refreshModes()
        self._refreshModeManager()
        return group

    def renameGroup(self, groupId):
        if not groupId or self._setupModeController is None:
            return
        try:
            group = self._setupModeController.getSetupModeGroup(groupId)
        except Exception as e:
            self._widget.showError("Setup mode groups", f"Could not read group: {e}")
            return
        label = self._widget.showNameDialog(
            "Rename setup mode group", "Group name:", group.get("label", "")
        )
        if not label or label == group.get("label"):
            return
        try:
            self._setupModeController.updateSetupModeGroup(groupId, label=label)
        except Exception as e:
            self._logger.error("Failed to rename setup mode group")
            self._logger.error(traceback.format_exc())
            self._widget.showError("Setup mode groups", f"Could not rename group: {e}")
            return
        self.refreshModes()
        self._refreshModeManager()

    def moveGroup(self, groupId, offset):
        if not groupId or self._setupModeController is None:
            return
        try:
            self._setupModeController.moveSetupModeGroup(groupId, offset)
        except Exception as e:
            self._logger.error("Failed to reorder setup mode group")
            self._logger.error(traceback.format_exc())
            self._widget.showError("Setup mode groups", f"Could not reorder group: {e}")
            return
        self.refreshModes()
        self._refreshModeManager()

    def setGroupVisible(self, groupId, visible):
        if not groupId or self._setupModeController is None:
            return
        try:
            self._setupModeController.updateSetupModeGroup(
                groupId, showInCompactWidget=bool(visible)
            )
        except Exception as e:
            self._logger.error("Failed to change setup mode group visibility")
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Setup mode groups", f"Could not update group visibility: {e}"
            )
            return
        self.refreshModes()
        self._refreshModeManager()

    def editGroupControls(self, groupId):
        if not groupId or self._setupModeController is None:
            return
        try:
            group = self._setupModeController.getSetupModeGroup(groupId)
            options = self._setupModeController.getSetupModeGroupControlOptions(groupId)
        except Exception as e:
            self._logger.error("Failed to inspect setup mode group controls")
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Setup mode group controls", f"Could not read group controls: {e}"
            )
            return

        ownedState = self._widget.showGroupControlsDialog(
            group.get("label", groupId), options.get("components") or []
        )
        if ownedState is None:
            return
        try:
            self._setupModeController.setSetupModeGroupOwnership(
                groupId, ownedState
            )
        except Exception as e:
            self._logger.error("Failed to update setup mode group controls")
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Setup mode group controls",
                f"Could not update group controls: {e}",
            )
            return
        try:
            overlaps = self._setupModeController.getSetupModeGroupOverlaps(groupId)
            if overlaps:
                lines = [
                    f'{entry["component"]}'
                    + (f' ({", ".join(entry["items"])})' if entry.get('items') else ' (All settings)')
                    + f' is also controlled by {entry["groupLabel"]}.'
                    for entry in overlaps
                ]
                self._widget.showWarnings("Shared controls (allowed)", lines)
        except Exception:
            self._logger.error('Could not display advisory group overlaps')
            self._logger.error(traceback.format_exc())
        try:
            self._activeModeNames = self._setupModeController.getLastAppliedModeNames()
            self._activeModeName = self._activeModeNames.get('general')
        except Exception:
            pass
        self.refreshModes()
        self._refreshModeManager()

    def deleteGroup(self, groupId):
        if not groupId or self._setupModeController is None:
            return
        try:
            group = self._setupModeController.getSetupModeGroup(groupId)
        except Exception as e:
            self._widget.showError("Setup mode groups", f"Could not read group: {e}")
            return
        if not self._widget.askDeleteGroup(group.get("label", groupId)):
            return
        try:
            self._setupModeController.deleteSetupModeGroup(groupId)
        except Exception as e:
            self._logger.error("Failed to delete setup mode group")
            self._logger.error(traceback.format_exc())
            self._widget.showError("Setup mode groups", f"Could not delete group: {e}")
            return
        self._activeModeNames.pop(groupId, None)
        getattr(self, '_selectedModeNames', {}).pop(groupId, None)
        self.refreshModes()
        self._refreshModeManager()

    def moveModeToGroup(self, modeName):
        if not modeName or self._setupModeController is None:
            return
        mode = self._getMode(modeName)
        if not mode:
            return
        groups = self._setupModeController.listSetupModeGroups()
        groupId = self._widget.showModeGroupDialog(
            modeName, groups, mode.get("groupId", "general")
        )
        if not groupId or groupId == mode.get("groupId", "general"):
            return
        oldGroupId = mode.get("groupId", "general")
        try:
            self._setupModeController.setSetupModeGroup(modeName, groupId)
        except Exception as e:
            self._logger.error(f'Failed to move setup mode "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError("Setup mode group", f"Could not move mode: {e}")
            return
        if getattr(self, '_selectedModeNames', {}).get(oldGroupId) == modeName:
            self._selectedModeNames.pop(oldGroupId, None)
        if self._activeModeMapping().get(oldGroupId) == modeName:
            self._activeModeNames.pop(oldGroupId, None)
            if oldGroupId == 'general' and self._activeModeName == modeName:
                self._activeModeName = None
        self.refreshModes(modeName)
        self._refreshModeManager(modeName)

    def editModeRequirements(self, modeName):
        if not modeName or self._setupModeController is None:
            return
        mode = self._getMode(modeName)
        if not mode:
            return
        try:
            groups = self._setupModeController.listSetupModeGroups()
            summaries = [
                self._makeModeSummary(self._setupModeController.getSetupMode(name))
                for name in self._setupModeController.listSetupModes()
            ]
            current = self._setupModeController.getSetupModeDependencies(modeName)
        except Exception as e:
            self._widget.showError("Setup mode requirements", f"Could not read requirements: {e}")
            return
        dependencies = self._widget.showModeRequirementsDialog(
            modeName, mode.get('groupId', 'general'), groups, summaries, current
        )
        if dependencies is None:
            return
        try:
            self._setupModeController.setSetupModeDependencies(modeName, dependencies)
        except Exception as e:
            self._logger.error(f'Failed to update requirements for setup mode "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError("Setup mode requirements", f"Could not update requirements: {e}")
            return
        self._clearActiveMode(modeName)
        self.refreshModes(modeName)
        self._refreshModeManager(modeName)

    def editModeControlValue(self, modeName, componentName, itemId, value):
        if not modeName or not componentName or not itemId or self._setupModeController is None:
            return
        try:
            self._setupModeController.setSetupModeStateItemValue(
                modeName, componentName, itemId, value
            )
        except Exception as e:
            self._logger.error(
                f'Failed to edit setup-mode control {componentName}:{itemId} in "{modeName}"'
            )
            self._logger.error(traceback.format_exc())
            self._widget.showError("Edit saved setup value", f"Could not edit saved value: {e}")
            return
        # Editing the stored preset does not actuate hardware.  It therefore
        # invalidates the clean-active marker for that preset until reloaded.
        self._clearActiveMode(modeName)
        self.refreshModes(modeName)
        self._refreshModeManager(modeName)

    def _selectionStatuses(self, selectedNames):
        if self._setupModeController is None:
            return {}
        method = getattr(self._setupModeController, 'getSetupModeSelectionStatuses', None)
        if not callable(method):
            return {}
        try:
            value = method(selectedNames)
            return value if isinstance(value, dict) else {}
        except Exception:
            self._logger.error('Failed to inspect setup mode selection status')
            self._logger.error(traceback.format_exc())
            return {}

    def _publishLastAppliedModes(self):
        """Record the cleanly applied preset of each group with every recording
        (``SetupMode:LastApplied``, group id -> preset name; empty when none).

        "Last applied", not "active": a control changed by hand after the
        apply does not clear the marker. Nothing listens for the key."""
        try:
            sharedAttrs = getattr(self.__dict__.get('_commChannel'), 'sharedAttrs', None)
            if sharedAttrs is None:
                return
            applied = {str(groupId): str(name)
                       for groupId, name in self._activeModeMapping().items() if name}
            if self.__dict__.get('_publishedLastAppliedModes') == applied:
                return
            sharedAttrs[(_attrCategory, _lastAppliedAttr)] = dict(applied)
            self._publishedLastAppliedModes = applied
        except Exception:  # noqa: BLE001 - metadata must not break the panel
            try:
                self._logger.debug('Could not publish the applied setup modes', exc_info=True)
            except Exception:  # noqa: BLE001
                pass

    def _activeModeMapping(self):
        if not hasattr(self, '_activeModeNames'):
            self._activeModeNames = {}
        if not self._activeModeNames and getattr(self, '_activeModeName', None):
            self._activeModeNames['general'] = self._activeModeName
        return dict(self._activeModeNames)

    def _setActiveMode(self, modeName, mode=None):
        if not modeName:
            return
        if mode is None:
            mode = self._getMode(modeName)
        groupId = (mode or {}).get('groupId', 'general')
        if not hasattr(self, '_activeModeNames'):
            self._activeModeNames = {}
        if not hasattr(self, '_selectedModeNames'):
            self._selectedModeNames = {}
        for oldGroupId, activeName in list(self._activeModeNames.items()):
            if activeName == modeName and oldGroupId != groupId:
                self._activeModeNames.pop(oldGroupId, None)
                if oldGroupId == 'general' and self._activeModeName == modeName:
                    self._activeModeName = None
        self._activeModeNames[groupId] = modeName
        self._selectedModeNames[groupId] = modeName
        if groupId == 'general':
            self._activeModeName = modeName
        elif self._activeModeName == modeName:
            self._activeModeName = None
        self._publishLastAppliedModes()

    def _clearActiveMode(self, modeName):
        if not hasattr(self, '_activeModeNames'):
            self._activeModeNames = {}
        for groupId, activeName in list(self._activeModeNames.items()):
            if activeName == modeName:
                self._activeModeNames.pop(groupId, None)
                if groupId == 'general':
                    self._activeModeName = None
        self._publishLastAppliedModes()

    def _clearSelectedMode(self, modeName):
        for groupId, selectedName in list(getattr(self, '_selectedModeNames', {}).items()):
            if selectedName == modeName:
                self._selectedModeNames.pop(groupId, None)

    def _renameActiveMode(self, oldName, newName):
        if not hasattr(self, '_selectedModeNames'):
            self._selectedModeNames = {}
        for groupId, selectedName in list(self._selectedModeNames.items()):
            if selectedName == oldName:
                self._selectedModeNames[groupId] = newName
        if not hasattr(self, '_activeModeNames'):
            self._activeModeNames = {}
        for groupId, activeName in list(self._activeModeNames.items()):
            if activeName == oldName:
                self._activeModeNames[groupId] = newName
                if groupId == 'general':
                    self._activeModeName = newName
        if getattr(self, '_activeModeName', None) == oldName:
            self._activeModeName = newName
            self._activeModeNames.setdefault('general', newName)
        self._publishLastAppliedModes()

    def _groupLabel(self, groupId):
        if self._setupModeController is None:
            return groupId
        try:
            return self._setupModeController.getSetupModeGroup(groupId).get('label', groupId)
        except Exception:
            return groupId

    def _getMode(self, modeName):
        if not modeName or self._setupModeController is None:
            return {}

        try:
            return self._setupModeController.getSetupMode(modeName)
        except Exception as e:
            self._logger.error(f'Failed to read setup mode "{modeName}"')
            self._logger.error(traceback.format_exc())
            self._widget.showError("Setup modes", f"Could not read setup mode: {e}")
            return {}

    @staticmethod
    def _includedComponentsForMode(mode):
        """Resolve active components without treating an explicit [] as legacy."""
        state = mode.get("state") or {}
        if "includedComponents" in mode:
            return list(mode.get("includedComponents") or [])
        return list(state.keys())

    def _modeExists(self, modeName):
        try:
            return modeName in self._setupModeController.listSetupModes()
        except Exception:
            self._logger.error("Failed to list setup modes")
            self._logger.error(traceback.format_exc())
            return False

    def _makeModeSummary(self, mode):
        name = mode["name"]
        shortcut = self._normalizeShortcut(mode.get("shortcut"))
        displayName = f"{name} ({shortcut})" if shortcut else name
        includedComponents = self._includedComponentsForMode(mode)

        groupId = mode.get("groupId", "general")
        return {
            "name": name,
            "groupId": groupId,
            "groupLabel": self._groupLabel(groupId),
            "displayName": displayName,
            "description": mode.get("description", ""),
            "shortcut": shortcut,
            "includedComponents": includedComponents,
            "includedComponentLabels": [
                self._componentLabel(componentName)
                for componentName in includedComponents
            ],
            "smartModeRoles": self._summarizeSmartModeRoles(name),
        }

    def _makeInspectModeDetails(self, mode):
        details = self._makeModeSummary(mode)
        state = mode.get("state") or {}
        included = self._includedComponentsForMode(mode)
        includedSet = set(included)
        savedComponents = list(state.keys())
        inactiveComponents = [
            componentName
            for componentName in savedComponents
            if componentName not in includedSet
        ]
        requires = dict(mode.get('requires') or {})
        requirementLabels = []
        for groupId, requiredMode in requires.items():
            requirementLabels.append(f"{self._groupLabel(groupId)} → {requiredMode}")
        try:
            controls = self._setupModeController.getSetupModePresetControls(mode['name'], includeInactive=True)
        except Exception:
            controls = []
        groupId = mode.get('groupId', 'general')
        try:
            availableComponents = self._setupModeController.getSetupModeGroupCaptureChoices(groupId)
        except Exception:
            availableComponents = {}
        candidateRequirements = {}
        try:
            for name in self._setupModeController.listSetupModes():
                candidate = self._setupModeController.getSetupMode(name)
                targetGroup = candidate.get('groupId', 'general')
                if targetGroup != groupId and name != mode['name']:
                    candidateRequirements.setdefault(targetGroup, []).append(name)
        except Exception:
            pass
        details.update({
            'availableComponents': availableComponents,
            'presetScopes': self._setupModeController.getSetupModePresetScopes(mode['name']),
            'requirementCandidates': candidateRequirements,
            'revision': self._setupModeController.getSetupModeRevision(mode['name']),
            "createdAt": mode.get("createdAt"),
            "updatedAt": mode.get("updatedAt"),
            "savedComponents": savedComponents,
            "inactiveComponents": inactiveComponents,
            "inactiveComponentLabels": [
                self._componentLabel(componentName)
                for componentName in inactiveComponents
            ],
            "requirements": requires,
            "requirementLabels": requirementLabels,
            "controls": controls,
            "stateSummary": self._summarizeSavedState(mode),
        })

        return details

    def _summarizeSavedState(self, mode):
        """Describe every remembered payload, marking dormant components clearly."""
        state = mode.get("state") or {}
        includedSet = set(self._includedComponentsForMode(mode))
        summaries = []

        for componentName, componentState in state.items():
            label = self._componentLabel(componentName)
            if componentName not in includedSet:
                label = f"{label} (inactive)"
            summaries.append(f"{label}:")

            # Delegate to backend (registry's describeComponentState)
            componentSummary = self._setupModeController.describeModeComponent(
                componentName, componentState
            )
            if componentSummary:
                for line in componentSummary:
                    summaries.append(f"  {line}")
            else:
                summaries.append("  (no description available)")

            summaries.append("")

        if summaries and summaries[-1] == "":
            summaries.pop()
        return summaries

    def _buildUpdateSummaries(
        self, savedMode, snapshot, captureOptions, *, stateScopes=None,
        runtimeSnapshot=None,
    ):
        """Build previews of what Update would *actually* change.

        For granular groups, first merge the projected runtime items with the
        saved payload. Comparing a sparse projection directly against the full
        old payload would incorrectly report unchanged, unowned fields as
        removed.
        """
        savedState = savedMode.get("state") or {}
        currentState = snapshot.get("state") or {}
        componentNames = self._includedComponentsForMode(savedMode)
        comparisonState = dict(currentState)
        for componentName in componentNames:
            scope = (stateScopes or {}).get(componentName) or {}
            if scope.get('kind') != 'items' or componentName not in currentState:
                continue
            comparisonState[componentName] = (
                self._setupModeController.mergeSetupModeComponentState(
                    componentName,
                    savedState.get(componentName),
                    currentState[componentName],
                    list(scope.get('items') or []),
                )
            )
        structuredDiff = self._setupModeController.diffModeComponentsStructured(
            savedState, comparisonState,
            **({'runtimeStateByComponent': runtimeSnapshot.get('state') or {},
                'stateScopes': stateScopes} if runtimeSnapshot is not None else {}),
        )

        summaries = []
        for componentName in componentNames:
            available = componentName in currentState
            diff = structuredDiff.get(componentName) or {
                'changed': False,
                'lines': [],
                'sections': [],
                'notice': None,
            }
            # Update is a change review, not a summary of every saved
            # component. Unavailable items stay in the warnings below; they
            # must not be selectable or silently re-snapshotted.
            if not available:
                continue
            if not (diff.get('changed') or any(
                section.get('changed') for section in diff.get('sections') or []
            )):
                continue
            options = captureOptions.get(componentName)
            scope = (stateScopes or {}).get(componentName) or {'kind': 'all'}
            # Restrict binding choices to the controls actually captured in this
            # candidate. This reads only the prepared state, never hardware.
            present = None
            if options and options.get('kind') == 'bindings':
                present = self._setupModeController.getSetupModeCapturedItemIds(
                    componentName, currentState[componentName])
            options = scopeCaptureOptions(options, scope, presentItems=present)
            summaries.append({
                'name': componentName,
                'label': self._componentLabel(componentName),
                'available': available,
                'selected': available,
                'diff': diff,
                'captureOptions': options,
            })
        return summaries

    def _componentLabel(self, componentName):
        if self._setupModeController is not None:
            try:
                label = self._setupModeController.getSetupModeComponentLabel(componentName)
                if label:
                    return label
            except Exception:
                self._logger.debug(
                    "Failed to resolve setup-mode component label for %s",
                    componentName,
                    exc_info=True,
                )

        return self._humanizeComponentName(componentName)

    @staticmethod
    def _humanizeComponentName(componentName):
        label = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(componentName)).strip()
        return label or str(componentName)

    def _showFailureNotices(self, failures):
        saved = set(self._safetySettings.get('suppressedFailures', []))
        visible = {tuple(f['key']): f['message'] for f in failures
                   if tuple(f['key']) not in saved}
        if visible and self._widget.showWarnings(
                'Setup mode not fully applied', list(visible.values()), allowSuppress=True):
            self._safetySettings['suppressedFailures'] = list(saved | visible.keys())

    def _showWarnings(self, title, warnings):
        visibleWarnings = self._filterSuppressedWarnings(warnings)
        if not visibleWarnings:
            return

        shouldSuppress = self._widget.showWarnings(
            title, visibleWarnings, allowSuppress=True
        )
        if shouldSuppress:
            self._suppressWarnings(visibleWarnings)

    def _filterSuppressedWarnings(self, warnings):
        suppressed = set(self._safetySettings.get("suppressedWarnings", []) or [])
        visibleWarnings = []
        seen = set()

        for warning in warnings:
            warning = str(warning)
            if warning in suppressed or warning in seen:
                continue
            visibleWarnings.append(warning)
            seen.add(warning)

        return visibleWarnings

    def _suppressWarnings(self, warnings):
        suppressedWarnings = list(self._safetySettings.get("suppressedWarnings", []) or [])
        suppressedSet = set(suppressedWarnings)

        for warning in warnings:
            warning = str(warning)
            if warning not in suppressedSet:
                suppressedWarnings.append(warning)
                suppressedSet.add(warning)

        self._safetySettings["suppressedWarnings"] = suppressedWarnings

    def _rebuildShortcuts(self, modeSummaries):
        """Rebuild mode shortcuts via the ShortcutManager (Phase 3d).
        
        Routes all mode shortcuts through the manager to fix the disposal leak
        (setParent(None) causes "Ambiguous shortcut overload" warnings).
        Mode shortcuts are registered as priority 1 (explicit user config),
        so they win in mode-vs-global conflicts per §7.4.
        """
        self._clearShortcuts()

        # Only route through manager if it's been injected
        if self._shortcutManager is None or self._shortcutsMenu is None or self._mainWindow is None:
            # Normal at startup; setShortcutManager registers these then.
            self._pendingShortcutSummaries = list(modeSummaries)
            self._logger.debug('ShortcutManager not injected yet; mode shortcuts '
                               'are registered when it is')
            return
        self._pendingShortcutSummaries = None

        from imswitch.imcommon.model import ShortcutScope

        for summary in modeSummaries:
            shortcutText = self._normalizeShortcut(summary.get("shortcut"))
            if not shortcutText:
                continue

            shortcut = QtGui.QKeySequence(shortcutText)
            if self._isEmptyShortcut(shortcut):
                continue

            modeName = summary["name"]
            actionId = f'mode.{modeName}'

            # Register mode shortcut with priority 1 (explicit user config)
            # Preserve existing behavior: source="shortcut" for safety confirmation
            self._shortcutManager.addOrUpdateAction(
                actionId=actionId,
                displayName=f'Apply Mode: {modeName}',
                callback=lambda mn=modeName: self._applyMode(mn, source="shortcut"),
                keySequence=shortcutText,
                scope=ShortcutScope.Application,
                owner=self._widget,
                priority=1,
                shortcutsMenu=self._shortcutsMenu,
                mainWindow=self._mainWindow
            )
            self._registeredModeActionIds.add(actionId)

    def _clearShortcuts(self):
        """Clear all mode shortcuts via the ShortcutManager (Phase 3d).
        
        Replaces the old setParent(None) leak with proper disposal.
        """
        if self._shortcutManager is None:
            self._registeredModeActionIds.clear()
            return

        # Remove exactly the mode actions THIS controller registered (robust to
        # renamed/deleted modes, which no longer appear in listSetupModes()).
        for actionId in self._registeredModeActionIds:
            self._shortcutManager.removeAction(actionId)
        self._registeredModeActionIds.clear()

    def _ensureShortcutAvailable(self, shortcut, targetModeName):
        if not shortcut:
            return True

        conflictModeName = self._findShortcutConflict(shortcut, targetModeName)
        if conflictModeName is None:
            return True

        if not self._widget.askShortcutConflict(shortcut, conflictModeName):
            return False

        self._setupModeController.updateSetupModeMetadata(
            conflictModeName, shortcut=""
        )
        return True

    def _findShortcutConflict(self, shortcut, targetModeName):
        shortcutKey = self._shortcutCompareKey(shortcut)
        if shortcutKey is None:
            return None

        for modeName in self._setupModeController.listSetupModes():
            if modeName == targetModeName:
                continue

            try:
                modeShortcut = self._setupModeController.getSetupMode(modeName).get("shortcut")
            except Exception:
                continue

            if self._shortcutCompareKey(modeShortcut) == shortcutKey:
                return modeName

        return None

    def _normalizeShortcut(self, shortcut):
        if shortcut is None:
            return None

        shortcutText = str(shortcut).strip()
        if not shortcutText:
            return None

        sequence = QtGui.QKeySequence(shortcutText)
        if self._isEmptyShortcut(sequence):
            return None

        return self._shortcutToText(sequence) or shortcutText

    def _shortcutCompareKey(self, shortcut):
        shortcut = self._normalizeShortcut(shortcut)
        if not shortcut:
            return None

        sequence = QtGui.QKeySequence(shortcut)
        try:
            text = sequence.toString(QtGui.QKeySequence.PortableText)
        except TypeError:
            text = sequence.toString()

        return (text or shortcut).lower()

    def _shortcutToText(self, sequence):
        try:
            return sequence.toString(QtGui.QKeySequence.NativeText).strip()
        except TypeError:
            return sequence.toString().strip()

    def _isEmptyShortcut(self, sequence):
        try:
            return sequence.isEmpty()
        except AttributeError:
            try:
                return sequence.count() == 0
            except Exception:
                return not sequence.toString()

    def _uniqueCopyName(self, modeName):
        baseName = f"{modeName} copy"
        candidate = baseName
        index = 2

        while self._modeExists(candidate):
            candidate = f"{baseName} {index}"
            index += 1

        return candidate

    def _asFloat(self, value):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _loadSafetySettings(self):
        settings = dict(self.defaultSafetySettings)

        try:
            with open(self._safetySettingsPath, "r", encoding="utf-8") as file:
                savedSettings = json.load(file)
            if isinstance(savedSettings, dict):
                savedSettings = dict(savedSettings)
                for key in ("suppressedWarnings", "suppressedFailures", "suppressedRequirementFailures"):
                    savedSettings.pop(key, None)
                savedSettings.pop("clearSuppressedWarnings", None)
                settings.update(savedSettings)
        except FileNotFoundError:
            pass
        except Exception:
            self._logger.error("Failed to load setup mode safety settings")
            self._logger.error(traceback.format_exc())

        for key in ("suppressedWarnings", "suppressedFailures", "suppressedRequirementFailures"):
            settings[key] = []
        return settings

    def _saveSafetySettings(self):
        try:
            persistentSettings = dict(self._safetySettings)
            for key in ("suppressedWarnings", "suppressedFailures", "suppressedRequirementFailures"):
                persistentSettings.pop(key, None)
            persistentSettings.pop("clearSuppressedWarnings", None)

            tmpPath = self._safetySettingsPath + ".tmp"
            with open(tmpPath, "w", encoding="utf-8") as file:
                json.dump(persistentSettings, file, indent=2, sort_keys=True)
                file.write("\n")
            os.replace(tmpPath, self._safetySettingsPath)
        except Exception:
            self._logger.error("Failed to save setup mode safety settings")
            self._logger.error(traceback.format_exc())
            self._widget.showError(
                "Setup mode safety",
                "Could not save setup mode safety settings."
            )

    def _summarizeSmartModeRoles(self, modeName):
        """Build summary of which workflows use this mode in which roles.

        Args:
            modeName: Name of the setup mode

        Returns:
            List[str]: Human-readable lines describing workflow role assignments,
            empty if this mode is not used in any smart microscopy workflow.
        """
        if not modeName:
            return []

        summary = []
        currentModes = getattr(self._setupInfo, 'smartMicroscopyModes', None) or {}
        currentEnabled = getattr(self._setupInfo, 'smartMicroscopyModeSwitchingEnabled', None) or {}

        for workflowName, workflowModes in currentModes.items():
            roles = []
            for role, assignedMode in workflowModes.items():
                if assignedMode == modeName:
                    roles.append(role)

            if roles:
                enabled = currentEnabled.get(workflowName, False)
                enabledText = "enabled" if enabled else "disabled"
                rolesText = ", ".join(sorted(roles))
                summary.append(f"{workflowName}: {rolesText} ({enabledText})")

        return summary

    def _buildWorkflowNames(self):
        """Build list of workflow names from controllers and setupInfo.

        Returns:
            List[str]: Sorted unique workflow names from controllers with
            SMART_MODE_WORKFLOW plus any workflow already in setupInfo smart
            microscopy configuration.
        """
        workflowNames = set()

        if self._setupModeController is not None:
            getWorkflowNames = getattr(
                self._setupModeController,
                'getSmartMicroscopyWorkflowNames',
                None,
            )
            if getWorkflowNames is not None:
                workflowNames.update(getWorkflowNames())
            else:
                controllers = getattr(self._setupModeController, '_controllers', {}) or {}
                for controller in controllers.values():
                    workflowName = getattr(controller, 'SMART_MODE_WORKFLOW', None)
                    if workflowName:
                        workflowNames.add(workflowName)

        currentModes = getattr(self._setupInfo, 'smartMicroscopyModes', None) or {}
        for workflowName in currentModes.keys():
            workflowNames.add(workflowName)

        currentPolicies = getattr(self._setupInfo, 'smartMicroscopyModePolicies', None) or {}
        for workflowName in currentPolicies.keys():
            workflowNames.add(workflowName)

        currentEnabled = getattr(self._setupInfo, 'smartMicroscopyModeSwitchingEnabled', None) or {}
        for workflowName in currentEnabled.keys():
            workflowNames.add(workflowName)

        return sorted(workflowNames)

    def _getCurrentSmartModeConfig(self):
        """Extract current smart microscopy configuration from setupInfo.

        Returns:
            Dict with 'modes', 'policies', 'enabled' keys containing current
            configuration.
        """
        modes = getattr(self._setupInfo, 'smartMicroscopyModes', None) or {}
        policies = getattr(self._setupInfo, 'smartMicroscopyModePolicies', None) or {}
        enabled = getattr(self._setupInfo, 'smartMicroscopyModeSwitchingEnabled', None) or {}

        return {
            'modes': {
                workflowName: dict(workflowModes or {})
                for workflowName, workflowModes in modes.items()
            } if modes else {},
            'policies': dict(policies) if policies else {},
            'enabled': dict(enabled) if enabled else {},
        }

    def _validateSmartModeConfig(self, config, availableModes):
        """Validate smart mode configuration against available modes.

        Args:
            config: Dict with 'modes', 'policies', 'enabled' keys
            availableModes: List of available setup mode names

        Returns:
            List[str]: Human-readable validation problems, empty if valid
        """
        return validate_smart_mode_config(config, availableModes)

    def _applySmartModeConfig(self, config):
        """Apply smart mode configuration to setupInfo and persist.

        Args:
            config: Dict with 'modes', 'policies', 'enabled' keys
        """
        modes = self._normalizeSmartModeRoleConfig(config.get('modes', {}))
        policies = self._normalizeSmartModePolicyConfig(config.get('policies', {}))
        enabled = self._normalizeSmartModeEnabledConfig(config.get('enabled', {}))

        self._replaceSetupInfoMapping('smartMicroscopyModes', modes)
        self._replaceSetupInfoMapping('smartMicroscopyModePolicies', policies)
        self._replaceSetupInfoMapping('smartMicroscopyModeSwitchingEnabled', enabled)

        if self._smartModeService is not None:
            self._smartModeService.updateConfig(
                self._setupInfo.smartMicroscopyModes,
                self._setupInfo.smartMicroscopyModePolicies,
            )

        options = configfiletools.loadOptions()[0]
        configfiletools.saveSetupInfo(options, self._setupInfo, sections=[
            'smartMicroscopyModes', 'smartMicroscopyModePolicies',
            'smartMicroscopyModeSwitchingEnabled'])

    def _normalizeSmartModeRoleConfig(self, modes):
        return normalize_smart_mode_role_config(modes)

    def _normalizeSmartModePolicyConfig(self, policies):
        return normalize_smart_mode_policy_config(policies)

    def _normalizeSmartModeEnabledConfig(self, enabled):
        return normalize_smart_mode_enabled_config(enabled)

    def _replaceSetupInfoMapping(self, attrName, mapping):
        existing = getattr(self._setupInfo, attrName, None)
        if not mapping:
            setattr(self._setupInfo, attrName, None)
            return

        if isinstance(existing, dict):
            existing.clear()
            existing.update(mapping)
            setattr(self._setupInfo, attrName, existing)
        else:
            setattr(self._setupInfo, attrName, mapping)


# Copyright (C) 2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
