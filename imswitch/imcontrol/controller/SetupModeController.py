import datetime
import hashlib
import json
import os
import re
import traceback
from copy import deepcopy
from dataclasses import dataclass, field
from typing import List
from urllib.parse import quote

from imswitch.imcommon.model import APIExport, dirtools, initLogger
from imswitch.imcontrol.model import getWidgetStatePersistence
from imswitch.imcontrol.model.workflows.smart_mode_workflow import SMART_MICROSCOPY_ROLES

from .setup_mode_value_fields import formatCompoundValue
from .setup_mode_apply_refusal import ComponentStateRefusal
from .setup_mode_bindings import (
    ComparisonStatus, EffectiveValue, aggregateComparisons,
    compareEffectiveValues, observeValue, resolveBinding,
)

from .basecontrollers import (
    ComponentStateApplyMode,
    SetupModeApplyPriority,
    StatefulComponentMixin,
    SetupModeComponentApplyResult,
)


@dataclass(frozen=True)
class ApplyOutcome:
    """Structured result of applying a setup mode.

    Carries human-readable ``warnings`` (including failure messages, as returned
    by ``loadSetupMode``) alongside structured component status:

    - ``failedComponents``: component names whose state application raised or explicitly refused.
    - ``warningComponents``: components that produced ordinary warnings.
    - ``failures``: individual refusals with a suppression key and display message.

    The non-interactive ``SmartMicroscopyModeService`` reads these fields
    structurally rather than parsing warning strings to decide whether a
    hardware-component apply failed (see plan §2 failure contract).
    """

    warnings: List[str] = field(default_factory=list)
    failedComponents: List[str] = field(default_factory=list)
    warningComponents: List[str] = field(default_factory=list)
    failures: List[dict] = field(default_factory=list)


class SetupModeController:
    """Backend for saving and applying named imcontrol setup modes.

    A setup mode is a JSON file containing state snapshots from controllers
    that implement StatefulComponentMixin. This controller intentionally does not know
    details of lasers, scans, detectors, etc.; each component controller owns
    its own serialization and restore behavior.
    """

    schemaVersion = 2
    legacySchemaVersions = (1,)
    groupSchemaVersion = 1
    defaultGroupId = "general"
    # Components declare their setup-mode application order through
    # ``setupModeApplyPriority``. This controller intentionally has no
    # component-name apply list, so adding an Olympus stand or another
    # beam-path component is a local controller decision.
    applyOrder = ()
    defaultApplyPriority = SetupModeApplyPriority.DEFAULT

    def __init__(self, controllers, setupInfo=None):
        self._controllers = controllers
        self._setupInfo = setupInfo
        self._logger = initLogger(self)

        # Track one cleanly applied preset per independent setup-mode group.
        # ``getLastAppliedModeName`` remains the compatibility view for the
        # default/general group used by SmartMicroscopyModeService.
        self._lastAppliedModeByGroup = {}
        # Compatibility alias for code/tests that still inspect the original
        # single-group marker directly.
        self._lastAppliedModeName = None
        # Selection is distinct from hardware verification: an applied preset
        # can be modified by another group without becoming unselected.
        self._selectedModeByGroup = {}
        self._warningApplyByGroup = {}
        self._lastLoadResult = None

        self._modeDir = os.path.join(dirtools.UserFileDirs.Root, 'imcontrol_setup_modes')
        self._groupsPath = os.path.join(
            dirtools.UserFileDirs.Root, 'imcontrol_setup_mode_groups.json'
        )
        os.makedirs(self._modeDir, exist_ok=True)
        self._ensureDefaultGroup()

    def getLastAppliedModeName(self):
        """Return the cleanly applied preset for the default/general group."""
        mapping = getattr(self, '_lastAppliedModeByGroup', {})
        if self.defaultGroupId in mapping:
            return mapping[self.defaultGroupId]
        return getattr(self, '_lastAppliedModeName', None)

    def canSkipSetupModeReapply(self, name):
        """Verify clean selection in its own group, rechecking dynamic controls.

        Components opt in only for effective scopes that require physical
        revalidation. Passive legacy modes retain the inexpensive marker check.
        """
        try:
            mode = self._loadModeByName(name)
            groupId = mode.get('groupId', self.defaultGroupId)
            if self.getLastAppliedModeNameForGroup(groupId) != name:
                return False
            if self._warningApplyByGroup.get(groupId) == name:
                return False
            controllers = self._getModeAwareControllers()
            for component in self._includedComponentsForMode(mode):
                scope = self._scopeForModeComponent(mode, component)
                if scope is None:
                    continue
                controller = controllers.get(component)
                if controller is None:
                    return False
                saved = (mode.get('state') or {}).get(component) or {}
                bindingItems = self._getBindingItems(controller, saved)
                if bindingItems is not None and (
                        scope.get('kind') == 'all' or
                        set(bindingItems) & set(scope.get('items') or [])):
                    return self.getSetupModeSelectionStatuses({groupId: name}).get(groupId) == 'applied'
                predicate = getattr(type(controller), 'requiresSetupModeRevalidation', None)
                if callable(predicate) and controller.requiresSetupModeRevalidation(
                        (mode.get('state') or {}).get(component) or {},
                        selectedItems=scope.get('items') if scope.get('kind') == 'items' else None):
                    return self.getSetupModeSelectionStatuses({groupId: name}).get(groupId) == 'applied'
            return True
        except Exception:
            # Never skip a move when the saved mode or hardware is unverifiable.
            self._logger.debug('Cannot verify setup-mode reapplication for %s', name, exc_info=True)
            return False

    @APIExport()
    def getLastAppliedModeNames(self):
        """Return cleanly applied preset names keyed by setup-mode group id."""
        return dict(self._lastAppliedModeByGroup)

    @APIExport()
    def getLastAppliedModeNameForGroup(self, groupId):
        """Return the cleanly applied preset for ``groupId``."""
        return self._lastAppliedModeByGroup.get(self._validateGroupId(groupId))

    @APIExport()
    def getSetupModeStorageDir(self):
        """Return the directory where setup mode JSON files are stored."""
        return self._modeDir

    @APIExport()
    def listSetupModeGroups(self):
        """Return configured setup-mode groups in display order."""
        groups = self._readGroups().get('groups') or []
        return deepcopy(sorted(groups, key=lambda group: group.get('order', 0)))

    @APIExport()
    def getSetupModeGroup(self, groupId):
        """Return one setup-mode group definition."""
        groupId = self._validateGroupId(groupId)
        for group in self.listSetupModeGroups():
            if group.get('id') == groupId:
                return group
        raise KeyError(f'Setup mode group "{groupId}" does not exist')

    @APIExport()
    def createSetupModeGroup(self, label, showInCompactWidget=True):
        """Create and persist a new independent setup-mode group."""
        label = self._validateGroupLabel(label)
        data = self._readGroups()
        groups = list(data.get('groups') or [])
        existingLabels = {str(group.get('label', '')).strip().casefold() for group in groups}
        if label.casefold() in existingLabels:
            raise ValueError(f'Setup mode group "{label}" already exists')

        baseId = self._groupIdFromLabel(label)
        groupId = baseId
        usedIds = {group.get('id') for group in groups}
        suffix = 2
        while groupId in usedIds:
            groupId = f'{baseId}_{suffix}'
            suffix += 1

        group = {
            'id': groupId,
            'label': label,
            'order': len(groups),
            'showInCompactWidget': bool(showInCompactWidget),
        }
        groups.append(group)
        self._writeGroups({'schemaVersion': self.groupSchemaVersion, 'groups': groups})
        return deepcopy(group)

    @APIExport()
    def updateSetupModeGroup(
        self, groupId, *, label=None, showInCompactWidget=None
    ):
        """Update user-editable metadata for a setup-mode group."""
        groupId = self._validateGroupId(groupId)
        data = self._readGroups()
        groups = list(data.get('groups') or [])
        target = None
        for group in groups:
            if group.get('id') == groupId:
                target = group
                break
        if target is None:
            raise KeyError(f'Setup mode group "{groupId}" does not exist')

        if label is not None:
            label = self._validateGroupLabel(label)
            for group in groups:
                if group is target:
                    continue
                if str(group.get('label', '')).strip().casefold() == label.casefold():
                    raise ValueError(f'Setup mode group "{label}" already exists')
            target['label'] = label
        if showInCompactWidget is not None:
            if groupId == self.defaultGroupId and not bool(showInCompactWidget):
                raise ValueError('The default setup mode group must remain visible')
            target['showInCompactWidget'] = bool(showInCompactWidget)

        self._writeGroups({'schemaVersion': self.groupSchemaVersion, 'groups': groups})
        return deepcopy(target)

    @APIExport()
    def moveSetupModeGroup(self, groupId, offset):
        """Move a group by ``offset`` positions and return the updated registry."""
        groupId = self._validateGroupId(groupId)
        groups = self.listSetupModeGroups()
        currentIndex = next(
            (index for index, group in enumerate(groups) if group.get('id') == groupId),
            None,
        )
        if currentIndex is None:
            raise KeyError(f'Setup mode group "{groupId}" does not exist')
        newIndex = max(0, min(len(groups) - 1, currentIndex + int(offset)))
        if newIndex != currentIndex:
            group = groups.pop(currentIndex)
            groups.insert(newIndex, group)
        for index, group in enumerate(groups):
            group['order'] = index
        self._writeGroups({'schemaVersion': self.groupSchemaVersion, 'groups': groups})
        return deepcopy(groups)

    @APIExport()
    def deleteSetupModeGroup(self, groupId):
        """Delete an empty non-default setup-mode group."""
        groupId = self._validateGroupId(groupId)
        if groupId == self.defaultGroupId:
            raise ValueError('The default setup mode group cannot be deleted')

        modesInGroup = [
            name for name in self.listSetupModes()
            if self._loadModeByName(name).get('groupId') == groupId
        ]
        if modesInGroup:
            raise ValueError(
                f'Setup mode group "{groupId}" still contains presets: ' +
                ', '.join(modesInGroup)
            )

        groups = [
            group for group in self.listSetupModeGroups()
            if group.get('id') != groupId
        ]
        for index, group in enumerate(groups):
            group['order'] = index
        self._writeGroups({'schemaVersion': self.groupSchemaVersion, 'groups': groups})
        self._lastAppliedModeByGroup.pop(groupId, None)

    @APIExport()
    def setSetupModeGroup(self, modeName, groupId):
        """Move a saved preset to another configured group."""
        groupId = self._validateExistingGroupId(groupId)
        mode = self._loadModeByName(modeName)
        oldGroupId = mode.get('groupId', self.defaultGroupId)
        if groupId != oldGroupId:
            dependents = self._findDependentModes(modeName)
            if dependents:
                raise ValueError(
                    f'Setup mode "{modeName}" is required by {", ".join(dependents)}; '
                    'remove those requirements before moving it to another group'
                )
            if groupId in (mode.get('requires') or {}):
                raise ValueError(
                    'A setup mode cannot be moved into a group from which it requires a preset'
                )
        included = self._includedComponentsForMode(mode)
        self._ownershipForComponents(
            groupId, included, allowImplicitExpansion=True
        )
        currentScopes = {name: self._scopeForModeComponent(mode, name)
                         for name in included}
        self._validatePresetScopes(
            groupId, included, currentScopes, historical=currentScopes,
        )
        mode['groupId'] = groupId
        mode['schemaVersion'] = self.schemaVersion
        mode['updatedAt'] = self._nowIso()
        self._writeMode(mode)
        if self._lastAppliedModeByGroup.get(oldGroupId) == modeName:
            self._lastAppliedModeByGroup.pop(oldGroupId, None)
        if oldGroupId == self.defaultGroupId and self._lastAppliedModeName == modeName:
            self._lastAppliedModeName = None
        return mode

    @APIExport()
    def getSetupModeComponents(self):
        """Return component names that currently support setup modes."""
        return sorted(self._getModeAwareControllers().keys())

    @APIExport()
    def getSetupModeComponentLabel(self, componentName):
        """Return a human-readable label declared by a setup-mode component."""
        controller = self._getModeAwareControllers().get(componentName)
        label = getattr(controller, 'setupModeDisplayName', None)
        return label or componentName

    @APIExport()
    def getSetupModeStateItems(self, componentName):
        """Return stable semantic setup-mode items declared by a component."""
        controller = self._getModeAwareControllers().get(componentName)
        if controller is None:
            return []
        try:
            specs = controller.getSetupModeStateItems() or []
        except Exception:
            self._logger.error(
                f'Failed to get setup-mode state items for "{componentName}"'
            )
            self._logger.error(traceback.format_exc())
            return []

        normalized = []
        seen = set()
        for spec in specs:
            if isinstance(spec, dict):
                itemId = spec.get('id')
                label = spec.get('label')
                section = spec.get('section')
                description = spec.get('description')
                editor = spec.get('editor')
            else:
                itemId = getattr(spec, 'id', None)
                label = getattr(spec, 'label', None)
                section = getattr(spec, 'section', None)
                description = getattr(spec, 'description', None)
                editor = getattr(spec, 'editor', None)
            if not isinstance(itemId, str) or not itemId.strip():
                raise ValueError(
                    f'Setup-mode state item in "{componentName}" has no valid id'
                )
            itemId = itemId.strip()
            if itemId in seen:
                raise ValueError(
                    f'Duplicate setup-mode state item "{itemId}" in "{componentName}"'
                )
            seen.add(itemId)
            normalized.append({
                'id': itemId,
                'label': str(label or itemId),
                'section': str(section) if section else None,
                'description': str(description) if description else None,
                'editor': deepcopy(editor) if isinstance(editor, dict) else None,
            })
        return normalized

    @APIExport()
    def getSetupModeGroupOwnership(self, groupId):
        """Return effective component/state ownership for one setup-mode group.

        Groups created before granular ownership is configured infer whole-
        component ownership from the union of their presets.  Once the Manager
        saves an explicit ``ownedState`` map, that map becomes authoritative.
        """
        groupId = self._validateExistingGroupId(groupId)
        group = self.getSetupModeGroup(groupId)
        if 'ownedState' in group:
            return deepcopy(group.get('ownedState') or {})
        return self._inferGroupOwnership(groupId)

    @APIExport()
    def isSetupModeGroupOwnershipExplicit(self, groupId):
        """Return whether a group has an explicitly configured ownership map."""
        return 'ownedState' in self.getSetupModeGroup(groupId)

    @APIExport()
    def setSetupModeGroupOwnership(self, groupId, ownedState):
        """Persist group scope; overlaps are advisory, never a save blocker.

        Each preset remains scoped to its group's controls. Across groups the
        same semantic item may be applied by either; the last applied value
        wins and the other group's status is re-evaluated.
        """
        groupId = self._validateExistingGroupId(groupId)
        normalized = self._normalizeOwnedState(ownedState)

        data = self._readGroups()
        target = None
        for group in data.get('groups') or []:
            if group.get('id') == groupId:
                target = group
                break
        if target is None:
            raise KeyError(f'Setup mode group "{groupId}" does not exist')
        target['ownedState'] = normalized
        self._writeGroups(data)

        # Ownership changes are explicit Manager operations.  Reconcile active
        # component membership at that point while keeping dormant payloads
        # intact, so later scope changes can re-enable them without recapture.
        for modeName in self.listSetupModes():
            mode = self._loadModeByName(modeName)
            if mode.get('groupId', self.defaultGroupId) != groupId:
                continue
            included = [
                name for name in self._includedComponentsForMode(mode)
                if name in normalized
            ]
            if included != self._includedComponentsForMode(mode):
                mode['includedComponents'] = included
                mode['updatedAt'] = self._nowIso()
                self._writeMode(mode)

        # Changing what a group owns changes the meaning of every preset in it;
        # no preset can still be claimed to match live hardware exactly.
        self._lastAppliedModeByGroup.pop(groupId, None)
        if groupId == self.defaultGroupId:
            self._lastAppliedModeName = None
        return deepcopy(target)

    @APIExport()
    def clearSetupModeGroupOwnership(self, groupId):
        """Return a group to legacy whole-component ownership inference."""
        groupId = self._validateExistingGroupId(groupId)
        data = self._readGroups()
        for group in data.get('groups') or []:
            if group.get('id') == groupId:
                group.pop('ownedState', None)
                self._writeGroups(data)
                self._lastAppliedModeByGroup.pop(groupId, None)
                if groupId == self.defaultGroupId:
                    self._lastAppliedModeName = None
                return deepcopy(group)
        raise KeyError(f'Setup mode group "{groupId}" does not exist')

    @APIExport()
    def getSetupModeGroupControlOptions(self, groupId):
        """Return Manager-facing component/item choices and current ownership."""
        groupId = self._validateExistingGroupId(groupId)
        ownership = self.getSetupModeGroupOwnership(groupId)
        options = []
        for componentName in self.getSetupModeComponents():
            options.append({
                'name': componentName,
                'label': self.getSetupModeComponentLabel(componentName),
                'scope': deepcopy(ownership.get(componentName)),
                'items': self.getSetupModeStateItems(componentName),
            })
        return {
            'groupId': groupId,
            'explicit': self.isSetupModeGroupOwnershipExplicit(groupId),
            'components': options,
        }

    @APIExport()
    def getSetupModeGroupCaptureChoices(self, groupId):
        """Describe which components can be captured by a group's presets.

        This is an advisory UX view of the *current* ownership rules, not a
        substitute for the validation performed again during a save.
        """
        group = self.getSetupModeGroup(groupId)
        explicit = 'ownedState' in group
        ownership = self.getSetupModeGroupOwnership(groupId)
        result = {}
        controllers = self._getModeAwareControllers()
        for componentName in self.getSetupModeComponents():
            scope = ownership.get(componentName)
            reason = ''
            if explicit and scope is None:
                reason = 'Not permitted by this group. Edit group Controls… first.'
            elif not explicit:
                scope = {'kind': 'all'}
            summary = ''
            if scope is not None:
                if scope.get('kind') == 'all':
                    summary = 'All settings'
                else:
                    specs = {item['id']: item for item in self.getSetupModeStateItems(componentName)}
                    names = []
                    for itemId in scope.get('items') or []:
                        spec = specs.get(itemId) or {}
                        section = spec.get('section')
                        label = spec.get('label') or itemId
                        if componentName == 'Settings' and section not in (None, 'Detector selection'):
                            label = f'{section} {label}'
                        names.append(label)
                    summary = 'Only: ' + ', '.join(names)
            result[componentName] = {
                'name': componentName,
                'label': self.getSetupModeComponentLabel(componentName),
                'allowed': not bool(reason),
                'scope': deepcopy(scope),
                'items': self.getSetupModeStateItems(componentName),
                'summary': summary,
                'reason': reason,
                'presetItemsOnly': getattr(type(controllers.get(componentName)),
                                           'setupModePresetItemsOnly', False) is True,
            }
        return result

    @APIExport()
    def getSetupModePresetScopes(self, modeName):
        """Effective per-preset controls, constrained by the group's permissions.

        Existing presets without ``controlScopes`` continue using their old
        group scope until their next Manager edit. Dormant payloads never grant
        permission to apply an item that the group has since disallowed.
        """
        mode = self._loadModeByName(modeName)
        return {
            name: scope for name in self._includedComponentsForMode(mode)
            if (scope := self._scopeForModeComponent(mode, name)) is not None
        }

    @APIExport()
    def getSetupModeUpdateScopes(self, modeName):
        """Scope upgrades requested only when the user explicitly Updates."""
        scopes = self.getSetupModePresetScopes(modeName)
        controllers = self._getModeAwareControllers()
        for componentName, scope in list(scopes.items()):
            upgrader = getattr(controllers.get(componentName),
                               'upgradeSetupModeUpdateScope', None)
            if callable(upgrader):
                scopes[componentName] = upgrader(scope)
        return scopes

    def _validatePresetScopes(self, groupId, requested, selectedScopes, *, historical=None):
        """Check per-preset choices against group permissions and known IDs."""
        allowed = self._ownershipForComponents(
            groupId, requested, allowImplicitExpansion=True,
        )
        chosen = {}
        for name in requested:
            groupScope = allowed[name]
            raw = (selectedScopes or {}).get(name, groupScope)
            if not isinstance(raw, dict):
                raise ValueError(f'Invalid selected controls for {name}')
            if raw.get('kind') == 'all':
                if groupScope.get('kind') != 'all':
                    raise ValueError(f'{name}: All settings is outside group permissions')
                chosen[name] = {'kind': 'all'}
                continue
            if raw.get('kind') != 'items':
                raise ValueError(f'Unknown control scope for {name}')
            items = list(dict.fromkeys(raw.get('items') or []))
            if not items:
                raise ValueError(f'{name} has no selected settings')
            available = {spec['id'] for spec in self.getSetupModeStateItems(name)}
            # Historical IDs can remain on an old preset, but cannot be added
            # to newly created presets after they are removed from the catalog.
            available.update((historical or {}).get(name, {}).get('items') or [])
            notAllowed = [item for item in items if item not in available or (
                groupScope.get('kind') == 'items' and
                item not in (groupScope.get('items') or [])
            )]
            if notAllowed:
                raise ValueError(f'{name}: setting(s) not permitted: {", ".join(notAllowed)}')
            chosen[name] = {'kind': 'items', 'items': items}
        return chosen

    def _fullBindingEditors(self, componentName, controller, state, specs=None, values=None):
        """Saved bindings editable under All settings without changing ownership.

        Grouped bindings may expose a different editor projection from granular
        ownership (Laser). Only already-saved controls can appear here.
        """
        if controller is None or state is None:
            return {}
        grouped = getattr(type(controller), 'getSetupModeFullBindingEditors', None)
        if callable(grouped):
            return controller.getSetupModeFullBindingEditors(state)
        specs = specs if specs is not None else {
            item['id']: item for item in self.getSetupModeStateItems(componentName)}
        if not any((spec.get('editor') or {}).get('binding') for spec in specs.values()):
            return {}
        values = values if values is not None else controller.getSetupModeStateItemValues(state)
        return {itemId: {**spec, 'value': values[itemId]}
                for itemId, spec in specs.items() if itemId in values and
                (spec.get('editor') or {}).get('binding')}

    def _patchFullBindingEditors(self, componentName, controller, state, values):
        allowed = self._fullBindingEditors(componentName, controller, state)
        if set(values) - set(allowed):
            raise ValueError(f'{componentName}: only saved binding controls may be edited under All settings')
        patch = getattr(type(controller), 'patchSetupModeFullBindingValues', None)
        if callable(patch):
            return controller.patchSetupModeFullBindingValues(state, values)
        return controller.patchSetupModeStateItemValues(state, values)

    @APIExport()
    def getSetupModePresetControls(self, modeName, *, includeInactive=False):
        """Return structured Manager rows for the controls owned by a preset."""
        mode = self._loadModeByName(modeName)
        groupId = mode.get('groupId', self.defaultGroupId)
        ownership = self.getSetupModeGroupOwnership(groupId)
        state = mode.get('state') or {}
        included = set(self._includedComponentsForMode(mode))
        controllers = self._getModeAwareControllers()
        rows = []
        catalog = (self.getSetupModeGroupCaptureChoices(groupId)
                   if includeInactive else {})
        eligible = [name for name, choice in catalog.items() if choice.get('allowed')]

        for componentName in dict.fromkeys([*ownership, *eligible, *included, *state]):
            if componentName not in included and not includeInactive:
                continue
            groupScope = ownership.get(componentName)
            if groupScope is None and componentName in eligible:
                groupScope = (catalog.get(componentName) or {}).get('scope')
            scope = self._scopeForModeComponent(mode, componentName)
            if groupScope is None:
                continue
            controller = controllers.get(componentName)
            componentState = state.get(componentName)
            label = self.getSetupModeComponentLabel(componentName)
            # Expose allowed but unselected items in the Manager catalog.
            # Only selected=True entries are shown as controlled in view mode.
            allowAll = groupScope.get('kind') == 'all'
            if allowAll and (not getattr(type(controller), 'setupModePresetItemsOnly', False)
                             or (scope and scope.get('kind') == 'all')):
                rows.append({
                    'componentName': componentName,
                    'componentLabel': label,
                    'included': componentName in included,
                    'selected': bool(scope and scope.get('kind') == 'all'),
                    'itemId': None,
                    'itemLabel': 'All settings',
                    'section': None,
                    'value': None,
                    'valuePresent': componentState is not None,
                    'valueText': (self._compactSetupModeStateSummary(componentName, componentState)
                                  if componentState is not None else 'Capture on Save'),
                    'editable': False,
                    'editor': None,
                })
            specs = {
                item['id']: item for item in self.getSetupModeStateItems(componentName)
            }
            full = bool(scope and scope.get('kind') == 'all')
            if full and not includeInactive and not (
                    callable(getattr(type(controller), 'getSetupModeFullBindingEditors', None)) or
                    any((spec.get('editor') or {}).get('binding') for spec in specs.values())):
                continue
            values = {}
            if controller is not None and componentState is not None:
                try:
                    values = dict(controller.getSetupModeStateItemValues(componentState) or {})
                except Exception:
                    self._logger.error(
                        f'Failed to read setup-mode item values for "{componentName}"'
                    )
                    self._logger.error(traceback.format_exc())
            try:
                fullEditors = self._fullBindingEditors(componentName, controller, componentState,
                                                       specs, values) if full else {}
            except Exception:
                self._logger.warning('Cannot expose saved binding editors for %s', componentName,
                                     exc_info=True)
                fullEditors = {}
            if full:
                specs.update(fullEditors)
                values.update({itemId: item['value'] for itemId, item in fullEditors.items()})
            bindingItems = {}
            if componentState is not None and any((spec.get('editor') or {}).get('binding')
                                                   for spec in specs.values()):
                try:
                    bindingItems = controller.getSetupModeBindingItems(componentState) or {}
                except Exception:
                    self._logger.debug('Cannot read saved binding metadata for %s', componentName,
                                       exc_info=True)
            allowedIds = (list(dict.fromkeys([*specs, *((scope or {}).get('items') or [])]))
                          if allowAll else list(groupScope.get('items') or []))
            for itemId in allowedIds:
                selected = bool((full and itemId in fullEditors) or
                                (scope and scope.get('kind') == 'items' and
                                 itemId in (scope.get('items') or [])))
                if not includeInactive and not selected:
                    continue
                spec = specs.get(itemId, {'id': itemId, 'label': itemId})
                present = itemId in values
                value = deepcopy(values.get(itemId)) if present else None
                editor = deepcopy(spec.get('editor')) if spec.get('editor') else None
                unavailableText = None
                if editor and editor.get('binding') and itemId in bindingItems:
                    binding = bindingItems[itemId].binding
                    if 'fallback' in binding:
                        editor['fixedDefault'] = deepcopy(binding['fallback'])
                    if (editor.get('fixedEditor') or {}).get('presentation') == 'dialog':
                        effective = resolveBinding(binding, bindingItems[itemId].spec)
                        if effective.available:
                            editor['fixedDefault'] = deepcopy(effective.value)
                            if binding.get('kind') == 'fixed' and editor.get('kind') == 'compound_binding':
                                # Compound values can carry saved provenance; expose only
                                # the resolved fields to the numeric editor. The component
                                # owns persistence and preserves untouched entries.
                                value = {'kind': 'fixed', 'value': deepcopy(effective.value)}
                        elif editor.get('kind') == 'compound_binding':
                            editor.pop('fixedDefault', None)
                            unavailableText = f'Unavailable: {effective.reason}'
                            if binding.get('kind') == 'fixed':
                                # Recapture an unresolved Fixed control to repair it.
                                editor = None
                valueText = unavailableText
                formatter = getattr(type(controller), 'getSetupModeItemValueText', None)
                if present and callable(formatter):
                    valueText = controller.getSetupModeItemValueText(itemId, value)
                rows.append({
                    'fullBinding': itemId in fullEditors,
                    'componentName': componentName,
                    'componentLabel': (spec.get('section') if componentName == 'Settings'
                                       and spec.get('section') not in (None, 'Detector selection')
                                       else label),
                    'included': componentName in included,
                    'selected': selected,
                    'itemId': itemId,
                    'itemLabel': spec.get('label') or itemId,
                    'section': spec.get('section'),
                    'description': spec.get('description'),
                    'value': value,
                    'valuePresent': present,
                    'valueText': ((valueText or self._formatSetupModeItemValue(value, editor=editor, compact=True))
                                  if present else 'Capture current on Save'),
                    'editable': bool(editor and controller is not None),
                    'editor': editor,
                })
        return rows

    def _compactSetupModeStateSummary(self, componentName, state):
        """Read a saved payload; never consult live hardware for its value."""
        controller = self._getModeAwareControllers().get(componentName)
        compact = getattr(controller, 'getSetupModeCompactSummary', None)
        if callable(compact):
            try:
                value = compact(state)
                if value:
                    return str(value).strip()
            except Exception:
                self._logger.warning('Cannot summarize saved %s state', componentName,
                                     exc_info=True)
        try:
            lines = self.describeModeComponent(componentName, state) or []
        except Exception:
            lines = []
        informative = []
        for line in lines:
            text = str(line).strip()
            if text and not text.endswith(':') and not text.lower().startswith('no '):
                informative.append(text)
        if not informative:
            return 'Saved (see Details…)'
        text = ' · '.join(informative[:2])
        if len(informative) > 2:
            text += ' · …'
        return text[:180] + ('…' if len(text) > 180 else '')

    @APIExport()
    def setSetupModeStateItemValue(self, modeName, componentName, itemId, value):
        """Edit one saved semantic item without applying anything to hardware."""
        mode = self._loadModeByName(modeName)
        groupId = mode.get('groupId', self.defaultGroupId)
        scope = self._scopeForModeComponent(mode, componentName)
        if not scope or scope.get('kind') != 'items' or itemId not in (scope.get('items') or []):
            raise ValueError(
                f'Setup-mode item "{componentName}:{itemId}" is not owned by group "{groupId}"'
            )
        state = mode.get('state') or {}
        if componentName not in state:
            raise ValueError(f'Setup mode "{modeName}" has no saved state for "{componentName}"')
        controller = self._getModeAwareControllers().get(componentName)
        if controller is None:
            raise ValueError(f'Setup-mode component "{componentName}" is not available')

        patched = controller.patchSetupModeStateItemValues(
            deepcopy(state[componentName]), {itemId: deepcopy(value)}
        )
        self._assertJSONSerializable(patched, componentName)
        mode['state'][componentName] = patched
        mode['updatedAt'] = self._nowIso()
        self._writeMode(mode)
        groupId = mode.get('groupId', self.defaultGroupId)
        if self._lastAppliedModeByGroup.get(groupId) == modeName:
            self._lastAppliedModeByGroup.pop(groupId, None)
            if groupId == self.defaultGroupId:
                self._lastAppliedModeName = None
        return mode

    @APIExport()
    def saveSetupModePresetEdits(
        self, modeName, *, name, description, shortcut, requires,
        includedComponents, itemValues=None, selectedScopes=None, expectedUpdatedAt=None,
        expectedRevision=None,
    ):
        """Validate and commit one Manager draft without applying hardware.

        Newly included components are captured once; existing stored payloads,
        including dormant ones, are not recaptured. Every requested change is
        validated against a copy before the first preset file is replaced.
        """
        original = self._loadModeByName(modeName)
        if (expectedRevision is not None and
                self.getSetupModeRevision(modeName) != expectedRevision):
            raise ValueError('This preset was changed elsewhere. Reopen it before saving.')
        if (expectedRevision is None and expectedUpdatedAt is not None and
                original.get('updatedAt') != expectedUpdatedAt):
            raise ValueError('This preset was changed elsewhere. Reopen it before saving.')
        newName = self._validateModeName(name)
        if newName != modeName and os.path.exists(self._modePathForName(newName)):
            raise FileExistsError(f'Setup mode "{newName}" already exists')
        shortcut = self._normalizeShortcut(shortcut)
        for otherName in self.listSetupModes():
            if otherName == modeName or not shortcut:
                continue
            other = self._loadModeByName(otherName)
            if self._normalizeShortcut(other.get('shortcut')) == shortcut:
                raise ValueError(f'Shortcut {shortcut} is already used by "{otherName}"')

        draft = deepcopy(original)
        groupId = draft.get('groupId', self.defaultGroupId)
        requested = list(dict.fromkeys(includedComponents or []))
        historical = {component: self._scopeForModeComponent(original, component) or {}
                      for component in requested}
        scopes = self._validatePresetScopes(
            groupId, requested, selectedScopes, historical=historical,
        )
        controllers = self._getModeAwareControllers()
        state = deepcopy(original.get('state') or {})
        edits = {}
        for edit in itemValues or []:
            componentName = edit.get('componentName')
            itemId = edit.get('itemId')
            scope = scopes.get(componentName) or {}
            if scope.get('kind') == 'all' and historical.get(componentName, {}).get('kind') == 'all':
                descriptor = self._fullBindingEditors(
                    componentName, controllers.get(componentName), state.get(componentName)).get(itemId)
            elif scope.get('kind') == 'items' and itemId in (scope.get('items') or []):
                descriptor = next((spec for spec in self.getSetupModeStateItems(componentName)
                                   if spec.get('id') == itemId), None)
            else:
                raise ValueError(f'Saved value {componentName}:{itemId} is outside group controls or not selected')
            if not descriptor or not descriptor.get('editor'):
                raise ValueError(f'{componentName}:{itemId} does not support direct editing')
            edits.setdefault(componentName, {})[itemId] = deepcopy(edit.get('value'))

        # Capture only missing selected values. Previously remembered but
        # deselected values remain in the dormant payload without being applied.
        # Directly supplied editor values do not require hardware capture.
        missingByComponent = {}
        for name, scope in scopes.items():
            controller = controllers.get(name)
            if controller is None:
                raise ValueError(f'Controller for {name} is unavailable')
            existing = state.get(name)
            prepare = getattr(controller, 'prepareSetupModeItemDraft', None)
            if existing is None and scope['kind'] == 'items' and callable(prepare):
                # Initialize a typed granular state without hardware access;
                # Laser items require a versioned payload even for direct edits.
                existing = prepare(None, selectedItems=scope['items'])
                state[name] = existing
            if scope['kind'] == 'all':
                previous = (original.get('controlScopes') or {}).get(name)
                if previous is None and name in self._includedComponentsForMode(original):
                    previous = self._scopeForModeComponent(original, name)
                # Expanding an item-only payload to All settings requires a
                # fresh complete snapshot; a sparse payload is not safe to
                # apply via applyComponentState().
                if existing is None or (previous and previous.get('kind') == 'items'):
                    missingByComponent[name] = None
                continue
            try:
                present = controller.getSetupModeStateItemValues(existing or {}) or {}
            except Exception as error:
                raise ValueError(f'Cannot read saved {name} settings: {error}') from error
            requireCapture = getattr(type(controller), 'setupModeEditsRequireCapturedItems', False) is True
            missingIds = [item for item in scope['items']
                          if item not in present and (requireCapture or item not in edits.get(name, {}))]
            if missingIds:
                missingByComponent[name] = missingIds
            if existing is None and name not in missingByComponent:
                state[name] = {}  # Explicit values will populate this payload.

        if missingByComponent:
            names = list(missingByComponent)
            captureScopes = {
                name: ({'kind': 'all'} if missingByComponent[name] is None
                       else {'kind': 'items', 'items': missingByComponent[name]})
                for name in names
            }
            result = self._snapshotComponents(
                names, controllers, previousStateByComponent=state,
                stateScopes=captureScopes,
            )
            if result.get('warnings'):
                raise ValueError('Cannot safely capture added settings: ' +
                                 '; '.join(str(w) for w in result['warnings']))
            captured = result.get('state') or {}
            for name in names:
                if name not in captured:
                    raise ValueError(f'Could not capture {name}')
                if missingByComponent[name] is None:
                    state[name] = captured[name]
                else:
                    state[name] = self.mergeSetupModeComponentState(
                        name, state.get(name), captured[name],
                        selectedParts=missingByComponent[name],
                    )

        # Components with multiple on-disk representations may provide an
        # optional per-item draft conversion.
        for name, scope in scopes.items():
            prepare = getattr(controllers[name], 'prepareSetupModeItemDraft', None)
            if scope.get('kind') == 'items' and callable(prepare):
                state[name] = prepare(state.get(name), selectedItems=scope['items'])

        for name, values in edits.items():
            controller = controllers[name]
            if scopes[name]['kind'] == 'all':
                state[name] = self._patchFullBindingEditors(
                    name, controller, deepcopy(state.get(name) or {}), values)
            else:
                state[name] = controller.patchSetupModeStateItemValues(
                    deepcopy(state.get(name) or {}), values,
                )
        for name, scope in scopes.items():
            if name not in state:
                raise ValueError(f'Missing saved payload for {name}')
            if scope.get('kind') == 'items':
                available = controllers[name].getSetupModeStateItemValues(state[name]) or {}
                missing = [item for item in scope['items'] if item not in available]
                if missing:
                    raise ValueError(f'{name}: no saved value for {", ".join(missing)}')

        for componentName, componentState in state.items():
            self._assertJSONSerializable(componentState, componentName)
        dependencies = self._normalizeDependencies(requires or {}, modeName=modeName)
        self._resolveSetupModeApplySequence(
            modeName, dependencyOverrides={modeName: dependencies},
        )
        for component in requested:
            scope = self._capturedExplicitScope(component, state.get(component), scopes.get(component),
                                                controllers.get(component))
            if scope is None:
                raise ValueError(f'{component}: no captured controls')
            scopes[component] = scope

        draft.update({
            'name': newName,
            'description': str(description or ''),
            'shortcut': shortcut,
            'requires': dependencies,
            'includedComponents': self._normalizeStoredIncludedComponents(requested, state),
            'controlScopes': {**(original.get('controlScopes') or {}), **scopes},
            'state': state,
            'schemaVersion': self.schemaVersion,
            'updatedAt': self._nowIso(),
        })

        # A rename may affect dependent preset files. Prepare their new contents
        # before writing; restore originals if a filesystem operation fails.
        dependents = {}
        if newName != modeName:
            for otherName in self._findDependentModes(modeName):
                other = self._loadModeByName(otherName)
                changed = deepcopy(other)
                changed['requires'] = {
                    group: (newName if value == modeName else value)
                    for group, value in (other.get('requires') or {}).items()
                }
                changed['updatedAt'] = self._nowIso()
                dependents[otherName] = (other, changed)

        written = []
        try:
            self._writeMode(draft)
            written.append(newName)
            for otherName, (_old, changed) in dependents.items():
                self._writeMode(changed)
                written.append(otherName)
            if newName != modeName:
                os.remove(self._modePathForName(modeName))
        except Exception:
            # Roll back already written files without losing the original preset.
            for otherName, (old, _changed) in dependents.items():
                if otherName in written:
                    self._writeMode(old)
            if newName != modeName:
                if os.path.exists(self._modePathForName(newName)):
                    os.remove(self._modePathForName(newName))
                if not os.path.exists(self._modePathForName(modeName)):
                    self._writeMode(original)
            elif modeName in written:
                self._writeMode(original)
            raise

        if self._lastAppliedModeByGroup.get(groupId) == modeName:
            self._lastAppliedModeByGroup.pop(groupId, None)
            if groupId == self.defaultGroupId:
                self._lastAppliedModeName = None
        return draft

    def getSetupModeRevision(self, modeName):
        """Content revision for detecting edits even within the same second."""
        mode = self._loadModeByName(modeName)
        canonical = json.dumps(mode, sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(canonical.encode('utf-8')).hexdigest()

    @APIExport()
    def getSetupModeDependencies(self, modeName):
        """Return ``group id -> preset name`` requirements for a preset."""
        mode = self._loadModeByName(modeName)
        return deepcopy(self._normalizeDependencies(mode.get('requires') or {}, modeName=modeName))

    @APIExport()
    def setSetupModeDependencies(self, modeName, dependencies):
        """Set cross-group requirements and reject invalid/cyclic graphs."""
        mode = self._loadModeByName(modeName)
        normalized = self._normalizeDependencies(dependencies or {}, modeName=modeName)
        mode['requires'] = normalized
        mode['updatedAt'] = self._nowIso()
        # Validate the prospective graph before writing it.
        overrides = {modeName: normalized}
        self._resolveSetupModeApplySequence(modeName, dependencyOverrides=overrides)
        self._writeMode(mode)
        groupId = mode.get('groupId', self.defaultGroupId)
        if self._lastAppliedModeByGroup.get(groupId) == modeName:
            self._lastAppliedModeByGroup.pop(groupId, None)
            if groupId == self.defaultGroupId:
                self._lastAppliedModeName = None
        return mode

    @APIExport()
    def getSetupModeApplySequence(self, modeName):
        """Return dependency-first preset names that would be applied."""
        return self._resolveSetupModeApplySequence(modeName)

    @staticmethod
    def _formatSetupModeItemValue(value, editor=None, *, compact=False):
        kind = (editor or {}).get('kind')
        if kind == 'power_binding':  # older editor descriptors
            kind = 'compound_binding'
        if kind == 'fields' and isinstance(value, dict):
            return formatCompoundValue(value, editor, compact=compact)
        if kind == 'compound_binding' and isinstance(value, dict) and value.get('kind') not in ('fixed', 'follow'):
            return formatCompoundValue(value, editor.get('fixedEditor') or {}, compact=compact)
        if kind in ('scalar_binding', 'roi', 'compound_binding') and isinstance(value, dict):
            reference = value.get(editor.get('referenceKey', {'scalar_binding': 'positionId', 'roi': 'preset',
                                   'compound_binding': 'reference'}[kind]))
            fixed = value.get(editor.get('valueKey', {'scalar_binding': 'angleDeg', 'roi': 'coordinates',
                               'compound_binding': 'value'}[kind]))
            choices = editor.get('choices') or []
            if reference is not None:
                label = next((str(c.get('label', reference)) for c in choices
                              if c.get('value') == reference), None)
                return f'Follow {label}' if label is not None else f'Unavailable preset: {reference}'
            if isinstance(fixed, (tuple, list)):
                fixedText = ', '.join(str(x) for x in fixed)
            elif isinstance(fixed, dict):
                fixedText = formatCompoundValue(fixed, editor.get('fixedEditor') or {}, compact=compact)
            else:
                fixedText = f"{fixed}{editor.get('unit', '')}"
            return 'Fixed · ' + fixedText
        if editor and editor.get('unit') and isinstance(value, (float, int)) and not isinstance(value, bool):
            return f"{value:g}{editor['unit']}"
        if editor and editor.get('kind') == 'enum':
            for choice in editor.get('choices') or []:
                if choice.get('value') == value:
                    return str(choice.get('label', value))
        if value is None:
            return '—'
        if isinstance(value, bool):
            return 'On' if value else 'Off'
        if isinstance(value, (list, tuple)):
            return ', '.join(str(item) for item in value)
        if isinstance(value, dict):
            return ', '.join(f'{key}={val}' for key, val in value.items())
        return str(value)

    def getSmartMicroscopyWorkflowNames(self):
        """Return smart-microscopy workflow names declared by controllers."""
        workflowNames = set()
        for controller in self._controllers.values():
            workflowName = getattr(controller, 'SMART_MODE_WORKFLOW', None)
            if workflowName:
                workflowNames.add(workflowName)
        return sorted(workflowNames)

    @APIExport()
    def isSetupModeHardwareCritical(self, componentName):
        """Return whether a setup-mode component changes safety-critical hardware."""
        controller = self._getModeAwareControllers().get(componentName)
        return bool(getattr(controller, 'setupModeHardwareCritical', False))

    @APIExport()
    def listSetupModes(self):
        """Return names of all saved setup modes."""
        modeNames = []

        for fileName in os.listdir(self._modeDir):
            if not fileName.endswith('.json'):
                continue

            path = os.path.join(self._modeDir, fileName)
            try:
                mode = self._readModeFile(path)
            except Exception:
                self._logger.error(f'Failed to read setup mode file: {path}')
                self._logger.error(traceback.format_exc())
                continue

            name = mode.get('name')
            if name:
                modeNames.append(name)

        return sorted(modeNames)

    @APIExport()
    def getSetupMode(self, name):
        """Return a saved setup mode by name."""
        return self._loadModeByName(name)

    @APIExport()
    def getSetupModeCaptureOptions(self, componentName, previousState=None):
        """Return optional component-owned capture options for Save/Update UI."""
        controller = self._getModeAwareControllers().get(componentName)
        if controller is None:
            return None
        try:
            return controller.getSetupModeCaptureOptions(previousState)
        except Exception:
            self._logger.error(
                f'Failed to get setup-mode capture options for "{componentName}"'
            )
            self._logger.error(traceback.format_exc())
            return None

    def getSetupModeCapturedItemIds(self, componentName, state):
        controller = self._getModeAwareControllers().get(componentName)
        if controller is None:
            return set()
        try:
            return set(controller.getSetupModeStateItemValues(state) or {})
        except Exception:
            self._logger.warning('Cannot determine captured items for %s', componentName,
                                 exc_info=True)
            return set()

    @APIExport()
    def getSetupModeUpdateCaptureOptions(self, componentName, previousState=None):
        """Return component-owned capture options for an Update operation."""
        controller = self._getModeAwareControllers().get(componentName)
        if controller is None:
            return None
        try:
            return controller.getSetupModeUpdateCaptureOptions(previousState)
        except Exception:
            self._logger.error(
                f'Failed to get setup-mode update options for "{componentName}"'
            )
            self._logger.error(traceback.format_exc())
            return None

    @APIExport()
    def snapshotSetupModeRuntimeState(self, componentNames=None):
        """Capture canonical component state exactly once without adapting it.

        Update dialogs use this immutable runtime snapshot for both preview and
        final merge, so accepting an Update never re-reads hardware.
        """
        modeAwareControllers = self._getModeAwareControllers()
        componentNames = self._normalizeComponentNames(componentNames, modeAwareControllers)
        return self._snapshotRuntimeComponents(componentNames, modeAwareControllers)

    @APIExport()
    def prepareSetupModeStateSnapshot(
        self, runtimeSnapshot, *, captureOptions=None, previousStateByComponent=None,
        stateScopes=None,
    ):
        """Adapt an already-captured runtime snapshot to setup-mode payloads."""
        modeAwareControllers = self._getModeAwareControllers()
        return self._prepareRuntimeSnapshot(
            runtimeSnapshot,
            modeAwareControllers,
            captureOptions=captureOptions,
            previousStateByComponent=previousStateByComponent,
            stateScopes=stateScopes,
        )

    @APIExport()
    def snapshotSetupModeState(
        self, componentNames=None, captureOptions=None, previousStateByComponent=None,
        stateScopes=None,
    ):
        """Snapshot selected setup-mode components without saving them."""
        modeAwareControllers = self._getModeAwareControllers()
        componentNames = self._normalizeComponentNames(componentNames, modeAwareControllers)
        runtimeSnapshot = self._snapshotRuntimeComponents(
            componentNames, modeAwareControllers
        )
        return self._prepareRuntimeSnapshot(
            runtimeSnapshot,
            modeAwareControllers,
            captureOptions=captureOptions,
            previousStateByComponent=previousStateByComponent,
            stateScopes=stateScopes,
        )

    @APIExport()
    def saveSetupMode(
        self, name, componentNames=None, description=None, shortcut=None,
        captureOptions=None, groupId=None,
    ):
        """Snapshot selected setup-mode components and save them as name.

        Args:
            name: Mode name.
            componentNames: Optional iterable of widget/component keys. If
                omitted, all currently supported setup-mode components are
                saved.
            description: Optional user description. If omitted while
                overwriting an existing mode, the previous description is
                preserved.
            shortcut: Optional shortcut text. If omitted while overwriting an
                existing mode, the previous shortcut is preserved. Pass an
                empty string to clear the shortcut.

        Returns:
            dict with keys "mode" and "warnings".
        """
        modeName = self._validateModeName(name)
        modeAwareControllers = self._getModeAwareControllers()
        componentNames = self._normalizeComponentNames(componentNames, modeAwareControllers)

        now = self._nowIso()
        createdAt = now
        existingMode = None
        try:
            existingMode = self._loadModeByName(modeName)
            createdAt = existingMode.get('createdAt', now)
        except FileNotFoundError:
            pass

        if groupId is None:
            groupId = (existingMode or {}).get('groupId', self.defaultGroupId)
        groupId = self._validateExistingGroupId(groupId)
        stateScopes = self._ownershipForComponents(
            groupId, componentNames, allowImplicitExpansion=True
        )

        previousStateByComponent = (existingMode or {}).get('state') or {}
        snapshot = self._snapshotComponents(
            componentNames,
            modeAwareControllers,
            captureOptions=captureOptions,
            previousStateByComponent=previousStateByComponent,
            stateScopes=stateScopes,
        )

        for componentName in componentNames:
            controller = modeAwareControllers.get(componentName)
            scope = stateScopes.get(componentName) or {}
            if (scope.get('kind') == 'items' and
                    callable(getattr(type(controller), 'prepareScopedSetupModeState', None)) and
                    componentName not in snapshot['state']):
                raise ValueError('Cannot capture selected settings: ' + '; '.join(snapshot['warnings']))

        for component in list(snapshot['includedComponents']):
            scope = self._capturedExplicitScope(component, snapshot['state'][component],
                                                stateScopes.get(component), modeAwareControllers[component])
            if scope is None:
                snapshot['includedComponents'].remove(component)
                snapshot['state'].pop(component, None)
                stateScopes.pop(component, None)
            else:
                stateScopes[component] = scope

        if description is None and existingMode is not None:
            description = existingMode.get('description', '')
        if shortcut is None and existingMode is not None:
            shortcut = existingMode.get('shortcut')

        mode = {
            'schemaVersion': self.schemaVersion,
            'name': modeName,
            'groupId': groupId,
            'description': description or '',
            'shortcut': self._normalizeShortcut(shortcut),
            'createdAt': createdAt,
            'updatedAt': now,
            'includedComponents': snapshot['includedComponents'],
            'controlScopes': {
                component: deepcopy(stateScopes[component])
                for component in snapshot['includedComponents']
                if component in stateScopes
            },
            'state': snapshot['state'],
            'requires': deepcopy((existingMode or {}).get('requires') or {}),
        }

        self._writeMode(mode)
        return {'mode': mode, 'warnings': snapshot['warnings']}

    @APIExport()
    def saveSetupModeFromState(
        self, name, stateByComponent, *, includedComponents=None,
        description=None, shortcut=None, groupId=None, selectedScopes=None,
    ):
        """Save an already-captured/merged setup-mode state without hardware I/O."""
        modeName = self._validateModeName(name)
        stateByComponent = stateByComponent or {}

        now = self._nowIso()
        createdAt = now
        existingMode = None
        try:
            existingMode = self._loadModeByName(modeName)
            createdAt = existingMode.get('createdAt', now)
        except FileNotFoundError:
            pass

        if description is None and existingMode is not None:
            description = existingMode.get('description', '')
        if shortcut is None and existingMode is not None:
            shortcut = existingMode.get('shortcut')
        if groupId is None:
            groupId = (existingMode or {}).get('groupId', self.defaultGroupId)
        groupId = self._validateExistingGroupId(groupId)
        effectiveIncluded = (
            list(stateByComponent.keys())
            if includedComponents is None else
            ([includedComponents] if isinstance(includedComponents, str) else list(includedComponents))
        )
        self._ownershipForComponents(
            groupId, effectiveIncluded, allowImplicitExpansion=True
        )

        savedState = {}
        for componentName, componentState in stateByComponent.items():
            componentState = deepcopy(componentState)
            self._assertJSONSerializable(componentState, componentName)
            savedState[componentName] = componentState

        includedComponents = self._normalizeStoredIncludedComponents(
            includedComponents, savedState
        )

        mode = {
            'schemaVersion': self.schemaVersion,
            'name': modeName,
            'groupId': groupId,
            'description': description or '',
            'shortcut': self._normalizeShortcut(shortcut),
            'createdAt': createdAt,
            'updatedAt': now,
            'includedComponents': includedComponents,
            'controlScopes': (
                {**deepcopy((existingMode or {}).get('controlScopes') or {}),
                 **self._validatePresetScopes(
                     groupId, includedComponents, selectedScopes,
                     historical=(existingMode or {}).get('controlScopes') or {},
                 )}
                if selectedScopes is not None
                else deepcopy((existingMode or {}).get('controlScopes') or {})
            ),
            'state': savedState,
            'requires': deepcopy((existingMode or {}).get('requires') or {}),
        }
        controllers = self._getModeAwareControllers()
        for component in list(mode['includedComponents']):
            controller = controllers.get(component)
            hook = getattr(type(controller), 'getSetupModeExplicitItemScope', None)
            if callable(hook) and controller.getSetupModeExplicitItemScope(savedState.get(component)) is not None:
                scope = self._scopeForModeComponent(mode, component)
                if scope is None:
                    mode['includedComponents'].remove(component)
                    mode['controlScopes'].pop(component, None)
                else:
                    mode['controlScopes'][component] = scope
        self._writeMode(mode)
        return {'mode': mode, 'warnings': []}

    @APIExport()
    def updateSetupModeMetadata(self, name, description=None, shortcut=None):
        """Update user-editable metadata for a saved setup mode."""
        mode = self._loadModeByName(name)

        if description is not None:
            mode['description'] = description or ''
        if shortcut is not None:
            mode['shortcut'] = self._normalizeShortcut(shortcut)

        mode['updatedAt'] = self._nowIso()
        self._writeMode(mode)
        return mode

    @APIExport()
    def renameSetupMode(self, name, newName):
        """Rename a saved setup mode and return the updated mode."""
        mode = self._loadModeByName(name)
        newModeName = self._validateModeName(newName)
        oldPath = self._modePathForName(name)
        newPath = self._modePathForName(newModeName)

        if os.path.exists(newPath):
            raise FileExistsError(f'Setup mode "{newModeName}" already exists')

        mode['name'] = newModeName
        mode['updatedAt'] = self._nowIso()
        self._writeMode(mode)

        if os.path.exists(oldPath):
            os.remove(oldPath)

        # Keep cross-group requirements valid when a referenced preset is renamed.
        for otherName in self.listSetupModes():
            if otherName == newModeName:
                continue
            otherMode = self._loadModeByName(otherName)
            requires = dict(otherMode.get('requires') or {})
            changed = False
            for requiredGroup, requiredMode in list(requires.items()):
                if requiredMode == name:
                    requires[requiredGroup] = newModeName
                    changed = True
            if changed:
                otherMode['requires'] = requires
                otherMode['updatedAt'] = self._nowIso()
                self._writeMode(otherMode)

        groupId = mode.get('groupId', self.defaultGroupId)
        if self._lastAppliedModeByGroup.get(groupId) == name:
            self._lastAppliedModeByGroup[groupId] = newModeName
        if groupId == self.defaultGroupId and self._lastAppliedModeName == name:
            self._lastAppliedModeName = newModeName

        return mode

    @APIExport()
    def duplicateSetupMode(self, name, newName, description=None, shortcut=''):
        """Duplicate a saved setup mode and return the new mode."""
        sourceMode = self._loadModeByName(name)
        newModeName = self._validateModeName(newName)

        if os.path.exists(self._modePathForName(newModeName)):
            raise FileExistsError(f'Setup mode "{newModeName}" already exists')

        now = self._nowIso()
        mode = deepcopy(sourceMode)
        mode['name'] = newModeName
        mode['description'] = (
            sourceMode.get('description', '') if description is None else description or ''
        )
        mode['shortcut'] = self._normalizeShortcut(shortcut)
        mode['createdAt'] = now
        mode['updatedAt'] = now

        self._writeMode(mode)
        return mode

    def applySetupMode(self, name, componentNames=None):
        """Apply a saved setup mode and return a structured outcome.

        Record individual explicit refusals and exceptions separately from
        ordinary warnings. Keep best-effort application within the mode; the
        dependency loader decides whether to continue to the next mode.

        Args:
            name: Saved mode name.
            componentNames: Optional iterable of widget/component keys. If
                omitted, the mode's saved component list is applied.

        Returns:
            ApplyOutcome: ``warnings``, ``failedComponents``, and
            ``warningComponents``.
        """
        mode = self._loadModeByName(name)
        modeAwareControllers = self._getModeAwareControllers()
        modeState = mode.get('state', {})

        isFullModeApply = componentNames is None
        if isFullModeApply:
            componentNames = self._includedComponentsForMode(mode)
        else:
            componentNames = self._normalizeComponentNames(componentNames, modeAwareControllers)

        componentNames = self._orderedComponentNames(componentNames, modeAwareControllers)
        warnings = []
        failedComponents = []
        warningComponents = []
        failures = []

        def recordFailure(component, refusal):
            message = f'Failed to apply "{component}": {refusal}'
            warnings.append(message)
            failures.append({'key': refusal.suppressionKey(component), 'message': message})
            self._appendUnique(failedComponents, component)
            self._logger.warning(message)

        # Any apply attempt may leave this group's hardware in an intermediate
        # state if a later component fails. Other independent groups remain
        # valid and must not be cleared.
        groupId = mode.get('groupId', self.defaultGroupId)
        self._lastAppliedModeByGroup.pop(groupId, None)
        if groupId == self.defaultGroupId:
            self._lastAppliedModeName = None

        # Use unified registry for apply
        registry = getWidgetStatePersistence()

        for componentName in componentNames:
            try:
                scope = self._scopeForModeComponent(mode, componentName)
                if scope is None:
                    # Dormant payloads are not restoration failures.
                    continue
                if componentName not in modeState:
                    recordFailure(componentName, ComponentStateRefusal(
                        f'Setup mode "{mode["name"]}" has no state for "{componentName}".'))
                    continue
                controller = modeAwareControllers.get(componentName)
                if controller is None:
                    recordFailure(componentName, ComponentStateRefusal(
                        f'Setup mode component "{componentName}" is not available.',
                        code='device_unavailable'))
                    continue
                if scope.get('kind') == 'items':
                    componentResult = controller.applySetupModeState(
                        modeState[componentName],
                        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
                        selectedItems=list(scope.get('items') or []),
                    )
                else:
                    # Apply directly through the component contract: the
                    # registry intentionally converts exceptions into *warning
                    # strings* for startup persistence. That would conceal a
                    # hard failure from a strict Requires dependency.
                    componentResult = controller.applyComponentState(
                        modeState[componentName],
                        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
                    )
                if isinstance(componentResult, SetupModeComponentApplyResult):
                    nativeWarnings = list(componentResult.warnings)
                    explicit = list(getattr(componentResult, 'failures', ()))
                    if componentResult.failed and not explicit:
                        explicit = [ComponentStateRefusal(
                            componentResult.failureReason or 'application failed')]
                else:
                    nativeWarnings = list(componentResult or [])
                    explicit = []
                for refusal in explicit + [w for w in nativeWarnings
                                            if isinstance(w, ComponentStateRefusal)]:
                    recordFailure(componentName, refusal)
                componentWarnings = [w for w in nativeWarnings
                                     if not isinstance(w, ComponentStateRefusal)]
            except Exception as e:
                self._logger.error(f'Failed to apply setup mode component: {componentName}')
                self._logger.error(traceback.format_exc())
                recordFailure(componentName, ComponentStateRefusal(str(e),
                    operation=type(e).__name__))
                continue

            if componentWarnings:
                warnings.extend([f'{componentName}: {warning}' for warning in componentWarnings])
                self._appendUnique(warningComponents, componentName)

        if isFullModeApply:
            self._selectedModeByGroup[groupId] = mode['name']
            if warnings:
                self._warningApplyByGroup[groupId] = mode['name']
            else:
                self._warningApplyByGroup.pop(groupId, None)

        if isFullModeApply and not warnings:
            self._lastAppliedModeByGroup[groupId] = mode['name']
            if groupId == self.defaultGroupId:
                self._lastAppliedModeName = mode['name']

        return ApplyOutcome(
            warnings=warnings,
            failedComponents=failedComponents,
            warningComponents=warningComponents,
            failures=failures,
        )

    @staticmethod
    def _getBindingItems(controller, state):
        # Class lookup avoids treating arbitrary MagicMock attributes as opt-ins.
        hook = getattr(type(controller), 'getSetupModeBindingItems', None)
        return controller.getSetupModeBindingItems(state) if callable(hook) else None

    @staticmethod
    def _bindingControlValues(controller, state, scope, bindingItems):
        """Resolve only owned semantic items, using the adapter's saved context."""
        expected = getattr(type(controller), 'getSetupModeExpectedItemValues', None)
        plain = (controller.getSetupModeExpectedItemValues(state) if callable(expected)
                 else controller.getSetupModeStateItemValues(state)) or {}
        unavailableHook = getattr(type(controller), 'getSetupModeUnavailableExpectedItems', None)
        unavailable = (controller.getSetupModeUnavailableExpectedItems(state)
                       if callable(unavailableHook) else {}) or {}
        keys = (set(plain) | set(bindingItems) | set(unavailable) if scope.get('kind') == 'all'
                else set(scope.get('items') or []))
        values = {}
        for item in keys:
            if item in unavailable:
                values[item] = (EffectiveValue(available=False, reason=unavailable[item]), None)
            elif item in bindingItems:
                entry = bindingItems[item]
                values[item] = (resolveBinding(entry.binding, entry.spec), entry.spec)
            elif item in plain:
                values[item] = (EffectiveValue(plain[item]), None)
            else:
                values[item] = (EffectiveValue(available=False, reason='Missing saved item'), None)
        return values

    def _bindingControlComparisons(self, controller, saved, raw, scope, bindingItems):
        """Per-item comparisons shared by runtime status and Update previews."""
        expected = self._bindingControlValues(controller, saved, scope, bindingItems)
        observed = controller.getSetupModeObservedItemValues(raw) or {}
        results = {}
        for item, (target, spec) in expected.items():
            if item not in observed:
                actual = EffectiveValue(available=False, reason='Missing runtime readback')
            else:
                actual = observeValue(observed[item], spec)
            options = {'valuesEqual': spec.valuesEqual} if spec else {}
            results[item] = compareEffectiveValues(target, actual, **options)
        return results

    def _compareBindingControls(self, controller, saved, raw, scope, bindingItems):
        return aggregateComparisons(self._bindingControlComparisons(
            controller, saved, raw, scope, bindingItems).values())

    def _presetControlValues(self, mode):
        """Produce semantic values only where the component supports them.

        A whole-component fallback remains opaque unless both presets own the
        full component, in which case exact payload comparison is meaningful.
        """
        result = {}
        for componentName in self._includedComponentsForMode(mode):
            state = (mode.get('state') or {}).get(componentName)
            scope = self._scopeForModeComponent(mode, componentName)
            if state is None or scope is None:
                continue
            controller = self._getModeAwareControllers().get(componentName)
            values = {}
            effective = None
            if controller is not None:
                try:
                    bindingItems = self._getBindingItems(controller, state)
                except Exception:
                    # Failed opt-in metadata is unknown, not an opaque conflict.
                    bindingItems = {}
                    effective = {}
                else:
                    try:
                        if bindingItems is not None:
                            effective = {}
                            effective = self._bindingControlValues(controller, state, scope, bindingItems)
                            values = {item: target.value for item, (target, _) in effective.items()
                                      if target.available}
                        else:
                            values = controller.getSetupModeStateItemValues(state) or {}
                    except Exception:
                        values = {}
            if scope.get('kind') == 'items':
                values = {item: values[item] for item in scope.get('items') or []
                          if item in values}
            result[componentName] = {'scope': scope, 'values': values,
                                     'payload': state, 'effective': effective}
        return result

    def _differentSharedControls(self, earlier, later):
        left = self._presetControlValues(earlier)
        right = self._presetControlValues(later)
        differences = []
        for component in sorted(set(left) & set(right)):
            a, b = left[component], right[component]
            aScope, bScope = a['scope'], b['scope']
            aItems = (set(aScope.get('items') or []) if aScope.get('kind') == 'items'
                      else set(a['values']))
            bItems = (set(bScope.get('items') or []) if bScope.get('kind') == 'items'
                      else set(b['values']))
            for item in sorted(aItems & bItems):
                if item not in a['values'] or item not in b['values']:
                    continue
                if a['effective'] is not None or b['effective'] is not None:
                    leftValue, leftSpec = (a['effective'] or {}).get(
                        item, (EffectiveValue(a['values'][item]), None))
                    rightValue, rightSpec = (b['effective'] or {}).get(
                        item, (EffectiveValue(b['values'][item]), None))
                    spec = rightSpec or leftSpec
                    options = {'valuesEqual': spec.valuesEqual} if spec else {}
                    differs = compareEffectiveValues(
                        leftValue, rightValue, allowFallback=True, **options,
                    ).status == ComparisonStatus.MISMATCH
                else:
                    differs = a['values'][item] != b['values'][item]
                if differs:
                    differences.append({
                        'component': component, 'itemId': item,
                        'previous': deepcopy(a['values'][item]),
                        'next': deepcopy(b['values'][item]),
                    })
            # No item-values contract: both whole-component snapshots still
            # provide a reliable exact comparison, but not an item-level diff.
            if (aScope.get('kind') == 'all' and bScope.get('kind') == 'all'
                    and a['effective'] is None and b['effective'] is None
                    and not (a['values'] or b['values'])
                    and a['payload'] != b['payload']):
                differences.append({'component': component, 'itemId': None,
                                    'previous': None, 'next': None})
        return differences

    @APIExport()
    def getSetupModeApplyConflicts(self, modeName, selectedModeNames=None):
        """Report *known differing* values that an apply would override.

        Same-value overlap is quiet. Unknown/opaque state is not presented as
        a definite value conflict. Required presets are evaluated in actual
        dependency order; other selected groups precede the requested chain.
        """
        sequence = self._resolveSetupModeApplySequence(modeName)
        planned = [self._loadModeByName(name) for name in sequence]
        affected = {mode.get('groupId', self.defaultGroupId) for mode in planned}
        selected = (selectedModeNames if selectedModeNames is not None
                    else self._selectedModeByGroup)
        earlier = []
        for groupId, selectedName in (selected or {}).items():
            if groupId in affected or not selectedName:
                continue
            try:
                mode = self._loadModeByName(selectedName)
            except (KeyError, FileNotFoundError, ValueError):
                continue
            if mode.get('groupId', self.defaultGroupId) == groupId:
                earlier.append(mode)
        conflicts = []
        for current in planned:
            for previous in earlier:
                if previous.get('groupId') == current.get('groupId'):
                    continue
                for diff in self._differentSharedControls(previous, current):
                    itemId = diff['itemId']
                    title = f'{diff["component"]} / {itemId}' if itemId else diff['component']
                    if itemId:
                        explanation = (f'{current["name"]} overrides {previous["name"]}: '
                                       f'{title} ({diff["previous"]!r} → {diff["next"]!r})')
                    else:
                        explanation = (f'{current["name"]} may override {previous["name"]}: '
                                       f'{title} (different whole-component states)')
                    conflicts.append(dict(diff, earlierPreset=previous['name'],
                                          laterPreset=current['name'], message=explanation))
            earlier.append(current)
        return conflicts

    @APIExport()
    def getSetupModeSelectionStatuses(self, selectedModeNames=None):
        """Read-only, best-effort comparison with live component state.

        'applied' requires every controlled value to be verifiably equal.
        'modified' requires a verifiable mismatch. If any controller cannot
        provide the needed readback, use 'unverified', never a false success.
        No hardware changes are performed here.
        """
        selected = (selectedModeNames if selectedModeNames is not None
                    else self._selectedModeByGroup)
        statuses = {}
        controllers = self._getModeAwareControllers()
        # Read each component only once per reconciliation.
        liveCache = {}
        for groupId, name in (selected or {}).items():
            if not name:
                continue
            try:
                mode = self._loadModeByName(name)
            except (KeyError, FileNotFoundError, ValueError):
                continue
            if mode.get('groupId', self.defaultGroupId) != groupId:
                continue
            if self._selectedModeByGroup.get(groupId) != name:
                statuses[groupId] = 'selected'
                continue
            if self._warningApplyByGroup.get(groupId) == name:
                statuses[groupId] = 'unverified'
                continue
            state = mode.get('state') or {}
            unknown = False
            modified = False
            for componentName in self._includedComponentsForMode(mode):
                controller = controllers.get(componentName)
                scope = self._scopeForModeComponent(mode, componentName)
                saved = state.get(componentName)
                if controller is None or scope is None or saved is None:
                    unknown = True
                    continue
                if componentName not in liveCache:
                    try:
                        liveCache[componentName] = controller.getComponentState()
                    except Exception:
                        liveCache[componentName] = None
                live = liveCache[componentName]
                if live is None:
                    unknown = True
                    continue
                # Opted-in components compare against raw readback, without
                # calling capture or refreshing a saved fallback.
                try:
                    bindingItems = self._getBindingItems(controller, saved)
                    if bindingItems is not None:
                        status = self._compareBindingControls(
                            controller, saved, live, scope, bindingItems)
                        modified |= status == 'modified'
                        unknown |= status == 'unverified'
                        continue
                except Exception:
                    unknown = True
                    continue
                # Named-mode snapshots can contain semantic fields absent
                # from startup state (notably Settings.currentDetector).
                # Reconstruct that read-only capture view before comparing.
                try:
                    live = controller.prepareSetupModeState(
                        deepcopy(live), captureOptions=None,
                        previousState=saved,
                    )
                except Exception:
                    unknown = True
                    continue
                if live is None:
                    unknown = True
                    continue
                comparison = getattr(controller, 'getSetupModeComparisonValues', None)
                if callable(comparison):
                    # Components with dynamic references (e.g. Follow ROI)
                    # compare saved intent against the *raw* live hardware
                    # readback, not a freshly inferred reference.
                    try:
                        wanted, actual = comparison(saved, liveCache[componentName])
                    except Exception:
                        unknown = True
                        continue
                    keys = (list(wanted) if scope.get('kind') == 'all' else
                            list(scope.get('items') or []))
                    for item in keys:
                        if item not in wanted or item not in actual:
                            unknown = True
                        elif wanted[item] != actual[item]:
                            modified = True
                    continue
                if scope.get('kind') == 'all':
                    # Identical native snapshots certify equality; different
                    # shapes may only be compared using item values.
                    if saved != live:
                        try:
                            wanted = controller.getSetupModeStateItemValues(saved) or {}
                            actual = controller.getSetupModeStateItemValues(live) or {}
                        except Exception:
                            wanted, actual = {}, {}
                        if any(key in actual and actual[key] != value
                               for key, value in wanted.items()):
                            modified = True
                        elif (isinstance(saved, dict) and isinstance(live, dict)
                              and saved.keys() == live.keys()):
                            modified = True
                        else:
                            unknown = True
                else:
                    try:
                        wanted = controller.getSetupModeStateItemValues(saved) or {}
                        actual = controller.getSetupModeStateItemValues(live) or {}
                    except Exception:
                        unknown = True
                        continue
                    for item in scope.get('items') or []:
                        if item not in wanted or item not in actual:
                            unknown = True
                        elif wanted[item] != actual[item]:
                            modified = True
            statuses[groupId] = ('modified' if modified else
                                 'unverified' if unknown else 'applied')
        return statuses

    @APIExport()
    def reconcileSetupModeSelections(self, selectedModeNames=None):
        """Re-evaluate clean markers after a manual/shared-control switch."""
        if selectedModeNames is not None:
            self._selectedModeByGroup.update(selectedModeNames)
        statuses = self.getSetupModeSelectionStatuses()
        for groupId, name in list(self._selectedModeByGroup.items()):
            if statuses.get(groupId) == 'applied':
                self._lastAppliedModeByGroup[groupId] = name
            else:
                self._lastAppliedModeByGroup.pop(groupId, None)
        self._lastAppliedModeName = self._lastAppliedModeByGroup.get(self.defaultGroupId)
        return statuses

    @staticmethod
    def _appendUnique(values, value):
        if value not in values:
            values.append(value)

    @APIExport()
    def getLastSetupModeLoadResult(self):
        """Outcome of the latest explicit load, separate from warning text."""
        return deepcopy(self._lastLoadResult)

    @APIExport(runOnUIThread=True)
    def loadSetupMode(self, name, componentNames=None):
        """Apply required presets first; only actual failures block dependents.

        Ordinary warnings are reported but allow the requested preset to be
        attempted. Explicit restoration failures block required presets. No automatic reapply occurs
        when a shared item is later changed by another group.
        """
        return self._loadSetupMode(name, componentNames=componentNames)

    def loadSetupModeWithRequirementConfirmation(self, name, confirmFailure):
        """Interactive-only entry point; the exported API remains strict.

        ``confirmFailure(requestedName, requiredName, outcome)`` is called
        synchronously after a required preset fails and before any further
        preset is attempted. Only explicit confirmation permits continuation.
        """
        return self._loadSetupMode(name, confirmFailure=confirmFailure)

    def _loadSetupMode(self, name, componentNames=None, confirmFailure=None):
        # A modal confirmation runs a nested Qt event loop. Do not allow a
        # second load to interleave with the paused sequence.
        if getattr(self, '_loadingSetupMode', False):
            raise RuntimeError('A setup mode load is already in progress.')
        self._loadingSetupMode = True
        try:
            if componentNames is not None:
                outcome = self.applySetupMode(name, componentNames)
                self._lastLoadResult = {
                    'requestedName': name, 'blocked': False, 'blockedBy': None,
                    'attemptedPresets': [name],
                    'appliedPresets': [name] if not outcome.failedComponents else [],
                    'requestedSucceeded': not outcome.failedComponents,
                    'failures': [dict(f, preset=name) for f in outcome.failures],
                }
                return outcome.warnings

            result = {
                'requestedName': name, 'blocked': False, 'blockedBy': None,
                'attemptedPresets': [], 'appliedPresets': [], 'overriddenRequirements': [],
                'requestedSucceeded': False, 'failures': [],
            }
            self._lastLoadResult = result
            warnings = []
            sequence = self._resolveSetupModeApplySequence(name)
            # Keep the dependency graph for this operation. An independent
            # sibling must not become unverified just because another failed.
            planned = {preset: self._loadModeByName(preset) for preset in sequence}
            degraded = set()

            def markUnverified(presetName):
                mode = planned[presetName]
                groupId = mode.get('groupId', self.defaultGroupId)
                if self._selectedModeByGroup.get(groupId) != presetName:
                    return
                # Reconciliation must not certify a dependent as clean
                # merely because its own component values match.
                self._warningApplyByGroup[groupId] = presetName
                self._lastAppliedModeByGroup.pop(groupId, None)
                if groupId == self.defaultGroupId:
                    self._lastAppliedModeName = None

            try:
                for presetName in sequence:
                    outcome = self.applySetupMode(presetName)
                    prefix = f'Required setup mode "{presetName}": ' if presetName != name else ''
                    warnings.extend(prefix + warning for warning in outcome.warnings)
                    result['attemptedPresets'].append(presetName)
                    result['failures'].extend(dict(f, preset=presetName,
                                                   message=prefix + f['message'])
                                              for f in outcome.failures)
                    if not outcome.failedComponents:
                        result['appliedPresets'].append(presetName)
                        if presetName == name:
                            result['requestedSucceeded'] = True
                    if presetName in degraded:
                        markUnverified(presetName)
                    if presetName != name and outcome.failedComponents:
                        degraded.add(presetName)
                        # Propagate through the planned dependency graph, even
                        # if the user cancels. A previously selected dependent
                        # may still be visible but is no longer verified.
                        for dependent in sequence:
                            if degraded.intersection((planned[dependent].get('requires') or {}).values()):
                                degraded.add(dependent)
                                markUnverified(dependent)
                        result['blocked'] = True
                        result['blockedBy'] = presetName
                        if confirmFailure is not None and confirmFailure(name, presetName, outcome) is True:
                            result['blocked'] = False
                            result['blockedBy'] = None
                            result['overriddenRequirements'].append(presetName)
                            continue
                        notice = (
                            f'Setup mode "{name}" was not applied because required preset '
                            f'"{presetName}" failed: {", ".join(outcome.failedComponents)}.'
                        )
                        result['blockingNotice'] = notice
                        warnings.append(notice)
                        break
                if not result['blocked'] and result['overriddenRequirements']:
                    failed = ', '.join(result['overriddenRequirements'])
                    result['overrideNotice'] = (
                        f'Setup mode "{name}" was attempted with unsatisfied requirements: {failed}. '
                        'It is not verified.'
                    )
                    warnings.append(result['overrideNotice'])
            finally:
                self.reconcileSetupModeSelections()
            return warnings
        finally:
            self._loadingSetupMode = False

    @APIExport()
    def getSetupModeComponentStates(self, componentName):
        """Return saved states for one component without interpreting their schema."""
        results = []
        for modeName in self.listSetupModes():
            try:
                mode = self._loadModeByName(modeName)
            except Exception:
                self._logger.error(f'Failed to inspect setup mode "{modeName}"')
                self._logger.error(traceback.format_exc())
                continue
            state = (mode.get('state') or {}).get(componentName)
            if state is not None:
                results.append({'modeName': modeName, 'state': state})
        return results

    @APIExport()
    def setSetupModeIncludedComponents(self, modeName, componentNames):
        """Change which already-saved component states are active for a mode.

        This is a metadata-only operation: it performs no hardware snapshot and
        leaves every saved component payload untouched, including dormant ones.
        """
        mode = self._loadModeByName(modeName)
        state = mode.get('state') or {}
        normalizedComponents = self._normalizeStoredIncludedComponents(
            componentNames, state
        )
        self._ownershipForComponents(
            mode.get('groupId', self.defaultGroupId),
            normalizedComponents,
            allowImplicitExpansion=True,
        )
        mode['includedComponents'] = normalizedComponents
        mode['updatedAt'] = self._nowIso()
        self._writeMode(mode)
        groupId = mode.get('groupId', self.defaultGroupId)
        if self._lastAppliedModeByGroup.get(groupId) == modeName:
            self._lastAppliedModeByGroup.pop(groupId, None)
            if groupId == self.defaultGroupId:
                self._lastAppliedModeName = None
        return mode

    @APIExport()
    def setSetupModePresetComponents(self, modeName, componentNames):
        """Edit active membership, capturing only newly added payloads.

        Existing saved component payloads (including inactive ones) are never
        recaptured. New payloads are read from the current microscope state and
        projected through the group's declared control scope. No hardware is
        actuated. Failed captures remain excluded and are reported as warnings.
        """
        mode = self._loadModeByName(modeName)
        controllers = self._getModeAwareControllers()
        requested = list(dict.fromkeys(componentNames or []))
        groupId = mode.get('groupId', self.defaultGroupId)
        scopes = self._ownershipForComponents(
            groupId, requested, allowImplicitExpansion=True
        )
        oldState = deepcopy(mode.get('state') or {})
        missing = [name for name in requested if name not in oldState]
        snapshot = self._snapshotComponents(
            missing, controllers, previousStateByComponent=oldState,
            stateScopes={name: scopes[name] for name in missing},
        ) if missing else {'state': {}, 'warnings': []}
        oldState.update(snapshot['state'])
        included = [name for name in requested if name in oldState]
        warnings = list(snapshot.get('warnings') or [])
        for name in missing:
            if name not in oldState and not any(f'"{name}"' in warning for warning in warnings):
                warnings.append(f'Could not capture "{name}"; it was not enabled.')
        mode['state'] = oldState
        mode['includedComponents'] = included
        mode['schemaVersion'] = self.schemaVersion
        mode['updatedAt'] = self._nowIso()
        self._writeMode(mode)
        if self._lastAppliedModeByGroup.get(groupId) == modeName:
            self._lastAppliedModeByGroup.pop(groupId, None)
            if groupId == self.defaultGroupId:
                self._lastAppliedModeName = None
        return {'mode': mode, 'warnings': warnings}

    @APIExport()
    def replaceSetupModeComponentState(self, modeName, componentName, componentState):
        """Atomically replace one component payload without changing membership."""
        mode = self._loadModeByName(modeName)
        state = dict(mode.get('state') or {})
        state[componentName] = componentState
        mode['state'] = state
        # Do not modify includedComponents here. A component may deliberately be
        # saved but inactive, e.g. while a referenced Laser preset is renamed.
        mode['updatedAt'] = self._nowIso()
        self._assertJSONSerializable(componentState, componentName)
        self._writeMode(mode)
        groupId = mode.get('groupId', self.defaultGroupId)
        if self._lastAppliedModeByGroup.get(groupId) == modeName:
            self._lastAppliedModeByGroup.pop(groupId, None)
            if groupId == self.defaultGroupId:
                self._lastAppliedModeName = None
        return mode

    @APIExport()
    def deleteSetupMode(self, name):
        """Delete a saved setup mode. Returns True if a file was removed."""
        path = self._modePathForName(name)
        if not os.path.exists(path):
            return False

        mode = self._loadModeByName(name)
        dependents = self._findDependentModes(name)
        if dependents:
            raise ValueError(
                f'Setup mode "{name}" is required by: ' + ', '.join(dependents)
            )
        os.remove(path)
        groupId = mode.get('groupId', self.defaultGroupId)
        if self._lastAppliedModeByGroup.get(groupId) == name:
            self._lastAppliedModeByGroup.pop(groupId, None)
        if groupId == self.defaultGroupId and self._lastAppliedModeName == name:
            self._lastAppliedModeName = None
        return True

    def describeModeComponent(self, componentName, state):
        """Generate a human-readable summary of a component's saved state.

        Delegates to the registry's describeComponentState method.

        Args:
            componentName: Name of the component (e.g., 'Laser', 'Settings').
            state: Component state dict.

        Returns:
            list[str]: Human-readable summary lines.
        """
        registry = getWidgetStatePersistence()
        if registry is None or not registry.isRegistered(componentName):
            return []
        
        try:
            return registry.describeComponentState(componentName, state)
        except Exception as e:
            self._logger.error(f'Failed to describe component state for "{componentName}": {e}')
            self._logger.error(traceback.format_exc())
            return [f"(error describing state: {e})"]

    @APIExport()
    def getSetupModeHazards(self, name, applyMode, context=None):
        """Return hazards for a preset and any presets it requires."""
        hazards = []
        sequence = self._resolveSetupModeApplySequence(name)
        if len(sequence) > 1:
            context = {**(context or {}), 'setupModeSequence': True}
        for presetName in sequence:
            mode = self._loadModeByName(presetName)
            state = mode.get('state') or {}
            activeState = {
                componentName: state[componentName]
                for componentName in self._includedComponentsForMode(mode)
                if componentName in state
            }
            controllers = self._getModeAwareControllers()
            for componentName, payload in list(activeState.items()):
                controller = controllers.get(componentName)
                hook = getattr(type(controller), 'getSetupModeExplicitItemScope', None)
                if not callable(hook) or controller.getSetupModeExplicitItemScope(payload) is None:
                    continue
                scope = self._scopeForModeComponent(mode, componentName)
                if scope is None:
                    activeState.pop(componentName)
                elif scope.get('kind') == 'items':
                    hazardProjector = getattr(type(controller), 'selectSetupModeHazardState', None)
                    projector = (controller.selectSetupModeHazardState if callable(hazardProjector)
                                 else controller.selectSetupModeStateItems)
                    activeState[componentName] = projector(payload, selectedItems=scope['items'])
            for hazard in self.getModeHazards(activeState, applyMode, context):
                hazard = dict(hazard)
                hazard.setdefault('setupModeName', presetName)
                hazards.append(hazard)
        return hazards

    def getModeHazards(self, stateByComponent, applyMode, context=None):
        """Identify potential hazards in a mode state before applying it.

        Delegates to the registry's getComponentStateHazards method for each
        component and aggregates the results.

        Args:
            stateByComponent: dict mapping component names to state dicts.
            applyMode: ComponentStateApplyMode value.
            context: Optional context dict (see spec §5.2).

        Returns:
            list[dict]: Aggregated hazard records (see spec §5.3).
        """
        registry = getWidgetStatePersistence()
        hazards = []

        for componentName, state in stateByComponent.items():
            if registry is None or not registry.isRegistered(componentName):
                continue

            try:
                componentHazards = registry.getComponentStateHazards(
                    componentName,
                    state,
                    apply_mode=applyMode,
                    context=context
                )
                # Tag each hazard with componentName if not already present
                for hazard in componentHazards:
                    if 'componentName' not in hazard:
                        hazard['componentName'] = componentName
                    hazards.append(hazard)
            except Exception as e:
                self._logger.error(f'Failed to get hazards for "{componentName}": {e}')
                self._logger.error(traceback.format_exc())

        return hazards

    def diffModeComponentsStructured(self, oldStateByComponent, newStateByComponent, *,
                                     runtimeStateByComponent=None, stateScopes=None):
        """Return ordered component-owned Update previews.

        The prepared candidate describes what would be saved. A preserved
        Follow binding can hide real runtime changes from that definition diff;
        when given the original snapshot, supplement it with verified mismatches.
        """
        modeAwareControllers = self._getModeAwareControllers()
        oldStateByComponent = oldStateByComponent or {}
        newStateByComponent = newStateByComponent or {}
        orderedNames = list(oldStateByComponent.keys())
        orderedNames.extend(
            name for name in newStateByComponent.keys() if name not in oldStateByComponent
        )
        diffs = {}
        for componentName in orderedNames:
            oldState = oldStateByComponent.get(componentName)
            newState = newStateByComponent.get(componentName)
            controller = modeAwareControllers.get(componentName)
            if controller is None:
                diffs[componentName] = {
                    'changed': oldState != newState,
                    'lines': ['(component not registered, cannot diff)'],
                    'sections': [],
                    'notice': None,
                }
                continue
            try:
                diffs[componentName] = controller.describeSetupModeUpdate(
                    oldState, newState
                )
                if (runtimeStateByComponent is not None and oldState is not None
                        and newState is not None
                        and componentName in runtimeStateByComponent):
                    self._addFollowUpdateDifferences(
                        controller, oldState, runtimeStateByComponent[componentName],
                        (stateScopes or {}).get(componentName) or {'kind': 'all'},
                        diffs[componentName],
                    )
            except Exception as e:
                self._logger.error(
                    f'Failed to diff component "{componentName}": {e}'
                )
                self._logger.error(traceback.format_exc())
                diffs[componentName] = {
                    'changed': oldState != newState,
                    'lines': [f'(error diffing: {e})'],
                    'sections': [],
                    'notice': None,
                }
        return diffs

    def _addFollowUpdateDifferences(self, controller, saved, raw, scope, diff):
        """Expose changed Follow values without changing the capture candidate.

        Unverified readbacks (including fallback-only resolution) are not
        definite differences. Ordinary definition diffs retain their existing
        behavior, including legacy migration and other captured fields.
        """
        if raw is None:
            return
        try:
            items = self._getBindingItems(controller, saved)
            if not items:
                return
            followed = {item for item, entry in items.items()
                        if entry.binding.get('kind') == 'follow'}
            if scope.get('kind') != 'all':
                followed.intersection_update(scope.get('items') or [])
            if not followed:
                return
            comparisons = self._bindingControlComparisons(
                controller, saved, raw,
                {'kind': 'items', 'items': sorted(followed)}, items)
            mismatches = {item: result for item, result in comparisons.items()
                          if result.status == ComparisonStatus.MISMATCH}
            if not mismatches:
                return
            # Descriptors supply user-facing labels/units, not comparison policy.
            # A retired or unavailable descriptor should not hide a mismatch.
            specs = {}
            try:
                for spec in controller.getSetupModeStateItems():
                    if isinstance(spec, dict):
                        specs[spec['id']] = spec
                    else:
                        specs[spec.id] = {'label': spec.label, 'section': spec.section,
                                          'editor': spec.editor}
            except Exception:
                pass
            sectionHook = getattr(type(controller), 'getSetupModeUpdateBindingSection', None)
            sections = {section['id']: section for section in diff.get('sections') or []}
            for item, result in mismatches.items():
                spec = specs.get(item, {})
                label = ' — '.join(filter(None, (spec.get('section'), spec.get('label')))) or item
                editor = spec.get('editor')
                expected = self._formatSetupModeItemValue(result.expected.value, editor)
                actual = self._formatSetupModeItemValue(result.actual.value, editor)
                lines = [f'- {label}: {expected} (expected)',
                         f'+ {label}: {actual} (current)']
                sectionId = (controller.getSetupModeUpdateBindingSection(item)
                             if callable(sectionHook) else None)
                target = sections.get(sectionId, diff)
                target.setdefault('lines', []).extend(lines)
                target['changed'] = True
                diff['changed'] = True
        except Exception as exc:
            self._logger.warning(f'Could not compare followed values for Update: {exc}')

    def diffModeComponents(self, oldStateByComponent, newStateByComponent):
        """Compatibility textual diff API backed by the structured contract."""
        structured = self.diffModeComponentsStructured(
            oldStateByComponent, newStateByComponent
        )
        return {
            componentName: list(diff.get('lines') or [])
            for componentName, diff in structured.items()
            if diff.get('changed') and diff.get('lines')
        }

    def mergeSetupModeComponentState(
        self, componentName, oldState, candidateState, selectedParts=None
    ):
        """Merge Update state, honoring the whole-component selection contract.

        ``None`` means that the user selected the *entire* component: replace
        its saved payload with the prepared runtime snapshot. Granular merge
        hooks are used only when an explicit subset of item IDs was selected.
        In particular, an empty list must not be confused with ``None``.
        """
        if selectedParts is None:
            return deepcopy(candidateState)
        controller = self._getModeAwareControllers().get(componentName)
        if controller is None:
            return deepcopy(candidateState)
        return controller.mergeSetupModeState(
            oldState, candidateState, selectedParts=selectedParts
        )

    def _getModeAwareControllers(self):
        """Discover the controllers that support setup modes.

        Per spec D1: every StatefulComponentMixin component is mode-eligible
        (each mode's includedComponents selects the subset it affects), except
        GuiLayout (window-dock-layout adapter, STARTUP_RESTORE-only, no hardware
        semantics). Discovery is over the controllers this SetupModeController
        was given — not the persistence registry — so it does not depend on
        registry state.
        """
        modeAwareControllers = {}

        for componentName, controller in self._controllers.items():
            if componentName == 'GuiLayout':
                continue
            if isinstance(controller, StatefulComponentMixin):
                modeAwareControllers[componentName] = controller

        return modeAwareControllers

    def _snapshotRuntimeComponents(self, componentNames, modeAwareControllers):
        warnings = []
        includedComponents = []
        state = {}
        registry = getWidgetStatePersistence()

        for componentName in componentNames:
            controller = modeAwareControllers.get(componentName)
            if controller is None:
                warnings.append(f'Setup mode component "{componentName}" is not available.')
                continue
            try:
                if registry is not None and registry.isRegistered(componentName):
                    componentState = registry.snapshotComponent(componentName)
                else:
                    componentState = None
                if componentState is None:
                    warnings.append(f'Failed to snapshot "{componentName}"')
                    continue
                self._assertJSONSerializable(componentState, componentName)
            except Exception as e:
                self._logger.error(
                    f'Failed to snapshot setup mode component: {componentName}'
                )
                self._logger.error(traceback.format_exc())
                warnings.append(f'Failed to snapshot "{componentName}": {e}')
                continue
            state[componentName] = componentState
            includedComponents.append(componentName)

        return {
            'includedComponents': includedComponents,
            'state': state,
            'warnings': warnings,
        }

    def _prepareRuntimeSnapshot(
        self, runtimeSnapshot, modeAwareControllers, *, captureOptions=None,
        previousStateByComponent=None, stateScopes=None,
    ):
        captureOptions = captureOptions or {}
        previousStateByComponent = previousStateByComponent or {}
        stateScopes = stateScopes or {}
        runtimeSnapshot = runtimeSnapshot or {}
        warnings = list(runtimeSnapshot.get('warnings') or [])
        state = {}
        includedComponents = []

        for componentName in runtimeSnapshot.get('includedComponents') or []:
            controller = modeAwareControllers.get(componentName)
            if controller is None:
                warnings.append(f'Setup mode component "{componentName}" is not available.')
                continue
            if componentName not in (runtimeSnapshot.get('state') or {}):
                continue
            try:
                scope = stateScopes.get(componentName)
                selectedItems = (list(scope.get('items') or [])
                                 if scope and scope.get('kind') == 'items' else None)
                # Some components capture optional physical observations. Give
                # them the effective scope before interpreting missing readback,
                # and let them return partial capture warnings without discarding
                # otherwise valid settings or existing bindings.
                scoped = getattr(type(controller), 'prepareScopedSetupModeState', None)
                if callable(scoped):
                    componentState, captureWarnings = controller.prepareScopedSetupModeState(
                        deepcopy(runtimeSnapshot['state'][componentName]),
                        captureOptions=captureOptions.get(componentName),
                        previousState=previousStateByComponent.get(componentName),
                        selectedItems=selectedItems,
                    )
                    warnings.extend(f'{componentName}: {w}' for w in captureWarnings)
                else:
                    componentState = controller.prepareSetupModeState(
                        deepcopy(runtimeSnapshot['state'][componentName]),
                        captureOptions=captureOptions.get(componentName),
                        previousState=previousStateByComponent.get(componentName),
                    )
                    if selectedItems is not None:
                        componentState = controller.selectSetupModeStateItems(
                            componentState, selectedItems=selectedItems,
                            previousState=previousStateByComponent.get(componentName),
                        )
                self._assertJSONSerializable(componentState, componentName)
            except Exception as e:
                self._logger.error(
                    f'Failed to prepare setup mode component: {componentName}'
                )
                self._logger.error(traceback.format_exc())
                warnings.append(f'Failed to prepare "{componentName}": {e}')
                continue
            state[componentName] = componentState
            includedComponents.append(componentName)

        return {
            'includedComponents': includedComponents,
            'state': state,
            'warnings': warnings,
        }

    def _snapshotComponents(
        self, componentNames, modeAwareControllers, *, captureOptions=None,
        previousStateByComponent=None, stateScopes=None,
    ):
        runtimeSnapshot = self._snapshotRuntimeComponents(
            componentNames, modeAwareControllers
        )
        return self._prepareRuntimeSnapshot(
            runtimeSnapshot,
            modeAwareControllers,
            captureOptions=captureOptions,
            previousStateByComponent=previousStateByComponent,
            stateScopes=stateScopes,
        )

    @staticmethod
    def _includedComponentsForMode(mode):
        """Return active components, preserving explicit empty membership.

        Modes written before ``includedComponents`` existed implicitly included
        every saved component. Once the field exists, its value is authoritative
        even when it is an empty list.
        """
        state = mode.get('state') or {}
        if 'includedComponents' in mode:
            return list(mode.get('includedComponents') or [])
        return list(state.keys())

    @staticmethod
    def _normalizeStoredIncludedComponents(componentNames, stateByComponent):
        if componentNames is None:
            componentNames = list(stateByComponent.keys())
        elif isinstance(componentNames, str):
            componentNames = [componentNames]
        else:
            try:
                componentNames = list(componentNames)
            except TypeError:
                raise TypeError(
                    'includedComponents must be None, a string, or an iterable of strings'
                )

        included = []
        missing = []
        for componentName in componentNames:
            if componentName not in stateByComponent:
                missing.append(componentName)
                continue
            if componentName not in included:
                included.append(componentName)

        if missing:
            missingText = ', '.join(f'"{name}"' for name in missing)
            raise ValueError(
                f'Included setup-mode component(s) have no saved state: {missingText}'
            )
        return included

    def _normalizeComponentNames(self, componentNames, modeAwareControllers):
        if componentNames is None:
            return sorted(modeAwareControllers.keys())

        if isinstance(componentNames, str):
            return [componentNames]

        try:
            return list(componentNames)
        except TypeError:
            raise TypeError('componentNames must be None, a string, or an iterable of strings')

    def _orderedComponentNames(self, componentNames, modeAwareControllers=None):
        componentNames = list(componentNames)
        if modeAwareControllers is None:
            modeAwareControllers = self._getModeAwareControllers()

        return [
            name
            for _, name in sorted(
                enumerate(componentNames),
                key=lambda item: (
                    self._componentApplyPriority(item[1], modeAwareControllers),
                    item[0],
                ),
            )
        ]

    def _componentApplyPriority(self, componentName, modeAwareControllers):
        controller = modeAwareControllers.get(componentName)
        priority = getattr(controller, 'setupModeApplyPriority', self.defaultApplyPriority)

        try:
            return int(priority)
        except (TypeError, ValueError):
            self._logger.warning(
                f'Setup mode component "{componentName}" has invalid '
                f'setupModeApplyPriority "{priority}"; using default order.'
            )
            return self.defaultApplyPriority

    def _validateModeName(self, name):
        if not isinstance(name, str):
            raise TypeError('Setup mode name must be a string')

        modeName = name.strip()
        if not modeName:
            raise ValueError('Setup mode name must not be empty')

        return modeName

    def _normalizeShortcut(self, shortcut):
        if shortcut is None:
            return None
        if not isinstance(shortcut, str):
            raise TypeError('Setup mode shortcut must be a string or None')

        shortcut = shortcut.strip()
        return shortcut if shortcut else None

    def _modePathForName(self, name):
        modeName = self._validateModeName(name)
        safeFileName = quote(modeName, safe='') + '.json'
        return os.path.join(self._modeDir, safeFileName)

    def _loadModeByName(self, name):
        path = self._modePathForName(name)
        if not os.path.exists(path):
            raise FileNotFoundError(f'Setup mode "{name}" does not exist')

        return self._readModeFile(path)

    def _readModeFile(self, path):
        with open(path, 'r', encoding='utf-8') as file:
            mode = json.load(file)

        schemaVersion = mode.get('schemaVersion')
        if schemaVersion == 1:
            # v1 had one implicit setup-mode axis. Normalize in memory only;
            # the file is upgraded when it is next explicitly written.
            mode = deepcopy(mode)
            mode['schemaVersion'] = self.schemaVersion
            mode['groupId'] = self.defaultGroupId
        elif schemaVersion != self.schemaVersion:
            raise ValueError(
                f'Unsupported setup mode schema version "{schemaVersion}" in {path}'
            )

        if not mode.get('name'):
            raise ValueError(f'Setup mode file has no name: {path}')

        if not isinstance(mode.get('state', {}), dict):
            raise ValueError(f'Setup mode state must be a dict: {path}')

        mode.setdefault('groupId', self.defaultGroupId)
        self._validateGroupId(mode['groupId'])
        mode['requires'] = self._normalizeDependencies(
            mode.get('requires') or {}, modeName=mode.get('name'), validateTargets=False
        )
        return mode

    def _normalizeDependencies(
        self, dependencies, *, modeName=None, validateTargets=True
    ):
        if dependencies is None:
            return {}
        if not isinstance(dependencies, dict):
            raise TypeError('Setup mode requirements must be a group-to-preset mapping')
        normalized = {}
        ownGroup = None
        if modeName and validateTargets:
            try:
                ownGroup = self._loadModeByName(modeName).get('groupId', self.defaultGroupId)
            except FileNotFoundError:
                ownGroup = None
        for rawGroupId, rawModeName in dependencies.items():
            groupId = self._validateGroupId(rawGroupId)
            requiredName = self._validateModeName(rawModeName)
            if ownGroup is not None and groupId == ownGroup:
                raise ValueError('A setup mode cannot require another preset from its own group')
            if validateTargets:
                self._validateExistingGroupId(groupId)
                requiredMode = self._loadModeByName(requiredName)
                actualGroup = requiredMode.get('groupId', self.defaultGroupId)
                if actualGroup != groupId:
                    raise ValueError(
                        f'Setup mode "{requiredName}" belongs to group "{actualGroup}", not "{groupId}"'
                    )
                if requiredName == modeName:
                    raise ValueError('A setup mode cannot require itself')
            normalized[groupId] = requiredName
        return normalized

    def _resolveSetupModeApplySequence(self, modeName, dependencyOverrides=None):
        dependencyOverrides = dependencyOverrides or {}
        ordered = []
        visiting = []
        visited = set()
        requiredByGroup = {}

        def visit(name):
            if name in visiting:
                cycle = visiting[visiting.index(name):] + [name]
                raise ValueError('Setup mode dependency cycle: ' + ' -> '.join(cycle))
            if name in visited:
                return
            mode = self._loadModeByName(name)
            visiting.append(name)
            requires = dependencyOverrides.get(name, mode.get('requires') or {})
            requires = self._normalizeDependencies(requires, modeName=name)
            for groupId, requiredName in requires.items():
                previous = requiredByGroup.get(groupId)
                if previous is not None and previous != requiredName:
                    raise ValueError(
                        f'Conflicting setup mode requirements for group "{groupId}": '
                        f'"{previous}" and "{requiredName}"'
                    )
                requiredByGroup[groupId] = requiredName
                visit(requiredName)
            visiting.pop()
            visited.add(name)
            ordered.append(name)

        visit(modeName)
        return ordered

    def _findDependentModes(self, requiredModeName):
        dependents = []
        for modeName in self.listSetupModes():
            if modeName == requiredModeName:
                continue
            try:
                mode = self._loadModeByName(modeName)
            except Exception:
                continue
            if requiredModeName in (mode.get('requires') or {}).values():
                dependents.append(modeName)
        return sorted(dependents)

    def _writeMode(self, mode):
        path = self._modePathForName(mode['name'])
        tmpPath = path + '.tmp'

        with open(tmpPath, 'w', encoding='utf-8') as file:
            json.dump(mode, file, indent=2, sort_keys=True)
            file.write('\n')

        os.replace(tmpPath, path)

    def _ensureDefaultGroup(self):
        if not os.path.exists(self._groupsPath):
            self._writeGroups({
                'schemaVersion': self.groupSchemaVersion,
                'groups': [self._defaultGroupDefinition()],
            })
            return

        data = self._readGroups()
        groups = list(data.get('groups') or [])
        if not any(group.get('id') == self.defaultGroupId for group in groups):
            groups.insert(0, self._defaultGroupDefinition())
            for index, group in enumerate(groups):
                group['order'] = index
            self._writeGroups({
                'schemaVersion': self.groupSchemaVersion,
                'groups': groups,
            })

    def _defaultGroupDefinition(self):
        return {
            'id': self.defaultGroupId,
            'label': 'Mode',
            'order': 0,
            'showInCompactWidget': True,
        }

    def _readGroups(self):
        if not os.path.exists(self._groupsPath):
            return {
                'schemaVersion': self.groupSchemaVersion,
                'groups': [self._defaultGroupDefinition()],
            }

        with open(self._groupsPath, 'r', encoding='utf-8') as file:
            data = json.load(file)

        if data.get('schemaVersion') != self.groupSchemaVersion:
            raise ValueError(
                'Unsupported setup mode group schema version '
                f'"{data.get("schemaVersion")}" in {self._groupsPath}'
            )
        groups = data.get('groups')
        if not isinstance(groups, list):
            raise ValueError('Setup mode group registry must contain a groups list')

        seenIds = set()
        seenLabels = set()
        normalized = []
        for index, rawGroup in enumerate(groups):
            if not isinstance(rawGroup, dict):
                raise ValueError('Setup mode group definitions must be objects')
            groupId = self._validateGroupId(rawGroup.get('id'))
            label = self._validateGroupLabel(rawGroup.get('label'))
            if groupId in seenIds:
                raise ValueError(f'Duplicate setup mode group id "{groupId}"')
            if label.casefold() in seenLabels:
                raise ValueError(f'Duplicate setup mode group label "{label}"')
            seenIds.add(groupId)
            seenLabels.add(label.casefold())
            group = {
                'id': groupId,
                'label': label,
                'order': int(rawGroup.get('order', index)),
                'showInCompactWidget': bool(
                    rawGroup.get('showInCompactWidget', True)
                ),
            }
            if 'ownedState' in rawGroup:
                group['ownedState'] = self._normalizeOwnedState(
                    rawGroup.get('ownedState') or {}, validateComponents=False
                )
            normalized.append(group)

        return {'schemaVersion': self.groupSchemaVersion, 'groups': normalized}

    def _writeGroups(self, data):
        tmpPath = self._groupsPath + '.tmp'
        with open(tmpPath, 'w', encoding='utf-8') as file:
            json.dump(data, file, indent=2, sort_keys=True)
            file.write('\n')
        os.replace(tmpPath, self._groupsPath)

    def _inferGroupOwnership(self, groupId):
        ownership = {}
        for modeName in self.listSetupModes():
            try:
                mode = self._loadModeByName(modeName)
            except Exception:
                continue
            if mode.get('groupId', self.defaultGroupId) != groupId:
                continue
            for componentName in self._includedComponentsForMode(mode):
                ownership[componentName] = {'kind': 'all'}
        return ownership

    def _normalizeOwnedState(self, ownedState, *, validateComponents=True):
        if ownedState is None:
            return {}
        if not isinstance(ownedState, dict):
            raise TypeError('Setup mode group ownedState must be a dict')

        controllers = self._getModeAwareControllers()
        normalized = {}
        for componentName, rawScope in ownedState.items():
            if componentName not in controllers and validateComponents:
                raise ValueError(
                    f'Setup mode component "{componentName}" is not available'
                )
            if rawScope is None:
                continue
            if isinstance(rawScope, str):
                rawScope = {'kind': rawScope}
            if not isinstance(rawScope, dict):
                raise TypeError(
                    f'Ownership scope for "{componentName}" must be an object'
                )
            kind = rawScope.get('kind', 'all')
            if kind == 'all':
                normalized[componentName] = {'kind': 'all'}
                continue
            if kind != 'items':
                raise ValueError(
                    f'Unsupported ownership kind "{kind}" for "{componentName}"'
                )
            rawItems = rawScope.get('items') or []
            if isinstance(rawItems, str):
                rawItems = [rawItems]
            items = []
            for itemId in rawItems:
                if not isinstance(itemId, str) or not itemId.strip():
                    raise ValueError(
                        f'Invalid setup-mode item id for "{componentName}"'
                    )
                itemId = itemId.strip()
                if itemId not in items:
                    items.append(itemId)
            if not items:
                continue
            if componentName in controllers and validateComponents:
                availableIds = {
                    item['id'] for item in self.getSetupModeStateItems(componentName)
                }
                unknown = [itemId for itemId in items if itemId not in availableIds]
                if unknown:
                    raise ValueError(
                        f'Unknown setup-mode item(s) for "{componentName}": ' +
                        ', '.join(unknown)
                    )
            normalized[componentName] = {'kind': 'items', 'items': items}
        return normalized

    def _findOwnershipConflicts(self, groupId, ownership):
        conflicts = []
        for group in self.listSetupModeGroups():
            otherGroupId = group.get('id')
            if otherGroupId == groupId:
                continue
            # Legacy/unconfigured groups keep Patch-1 behavior until the user
            # explicitly opts them into ownership management.  This avoids a
            # migration deadlock when old groups currently overlap.
            if 'ownedState' not in group:
                continue
            other = self.getSetupModeGroupOwnership(otherGroupId)
            for componentName in sorted(set(ownership) & set(other)):
                scope = ownership[componentName]
                otherScope = other[componentName]
                if scope.get('kind') == 'all' or otherScope.get('kind') == 'all':
                    conflicts.append({
                        'component': componentName,
                        'items': None,
                        'groupId': otherGroupId,
                        'groupLabel': group.get('label', otherGroupId),
                    })
                    continue
                overlap = sorted(
                    set(scope.get('items') or []) & set(otherScope.get('items') or [])
                )
                if overlap:
                    conflicts.append({
                        'component': componentName,
                        'items': overlap,
                        'groupId': otherGroupId,
                        'groupLabel': group.get('label', otherGroupId),
                    })
        return conflicts

    @APIExport()
    def getSetupModeGroupOverlaps(self, groupId, ownedState=None):
        """Advisory overlap metadata, not a validation error.

        Only explicitly scoped *other* groups are considered, matching the
        migration-friendly ownership catalogue. Implicit legacy ownership is
        included below via effective ownership to avoid hiding older presets.
        """
        groupId = self._validateExistingGroupId(groupId)
        ownership = (self._normalizeOwnedState(ownedState)
                     if ownedState is not None
                     else self.getSetupModeGroupOwnership(groupId))
        overlaps = self._findOwnershipConflicts(groupId, ownership)
        for group in self.listSetupModeGroups():
            otherId = group.get('id')
            if otherId == groupId or 'ownedState' in group:
                continue
            other = self.getSetupModeGroupOwnership(otherId)
            for component in sorted(set(ownership) & set(other)):
                a, b = ownership[component], other[component]
                if a.get('kind') == 'all' or b.get('kind') == 'all':
                    items = None
                else:
                    items = sorted(set(a.get('items') or []) & set(b.get('items') or []))
                    if not items:
                        continue
                overlaps.append({'component': component, 'items': items,
                                 'groupId': otherId,
                                 'groupLabel': group.get('label', otherId)})
        return overlaps

    @staticmethod
    def _formatOwnershipConflicts(conflicts):
        entries = []
        for conflict in conflicts:
            component = conflict['component']
            groupLabel = conflict['groupLabel']
            items = conflict.get('items')
            if items:
                entries.append(
                    f'{component} ({", ".join(items)}) is already controlled by "{groupLabel}"'
                )
            else:
                entries.append(
                    f'{component} overlaps whole-component control in "{groupLabel}"'
                )
        return 'Setup mode group ownership conflict: ' + '; '.join(entries)

    def _ownershipForComponents(self, groupId, componentNames, *, allowImplicitExpansion):
        group = self.getSetupModeGroup(groupId)
        explicit = 'ownedState' in group
        ownership = self.getSetupModeGroupOwnership(groupId)
        componentNames = list(componentNames)

        if explicit:
            outside = [name for name in componentNames if name not in ownership]
            if outside:
                raise ValueError(
                    f'Setup mode group "{group.get("label", groupId)}" does not control: ' +
                    ', '.join(outside) + '. Edit the group controls first.'
                )
            return {name: deepcopy(ownership[name]) for name in componentNames}

        prospective = deepcopy(ownership)
        for componentName in componentNames:
            prospective[componentName] = {'kind': 'all'}
        # Inferred legacy groups may overlap explicitly scoped groups. This
        # is now advisory, not a hard error; applying a preset can warn about
        # concrete differing values instead of rejecting legitimate use.
        return {name: deepcopy(prospective[name]) for name in componentNames}

    def _capturedExplicitScope(self, componentName, state, scope, controller=None):
        """Some compound components own only the items present in a snapshot.

        All remains a group permission, not an instruction to acquire missing
        items in an existing preset. Components opt in via a saved-state hook.
        """
        if scope is None:
            return None
        if controller is None:
            controller = self._getModeAwareControllers().get(componentName)
        hook = getattr(type(controller), 'getSetupModeExplicitItemScope', None)
        if not callable(hook):
            return deepcopy(scope)
        ids = controller.getSetupModeExplicitItemScope(state)
        if ids is None:
            return deepcopy(scope)
        permitted = None if scope.get('kind') == 'all' else set(scope.get('items') or [])
        items = [item for item in ids if permitted is None or item in permitted]
        return {'kind': 'items', 'items': items} if items else None

    def _scopeForModeComponent(self, mode, componentName):
        if componentName not in self._includedComponentsForMode(mode):
            return None
        groupId = mode.get('groupId', self.defaultGroupId)
        group = self.getSetupModeGroup(groupId)
        allowed = self.getSetupModeGroupOwnership(groupId).get(componentName)
        if 'ownedState' not in group:
            allowed = {'kind': 'all'}
        if allowed is None:
            return None
        chosen = (mode.get('controlScopes') or {}).get(componentName, allowed)
        if chosen.get('kind') == 'all':
            scope = allowed
        elif allowed.get('kind') == 'all':
            scope = chosen
        else:
            permitted = set(allowed.get('items') or [])
            items = [item for item in chosen.get('items') or [] if item in permitted]
            scope = {'kind': 'items', 'items': items} if items else None
        return self._capturedExplicitScope(componentName, (mode.get('state') or {}).get(componentName), scope)

    def _validateGroupLabel(self, label):
        if not isinstance(label, str):
            raise TypeError('Setup mode group label must be a string')
        label = label.strip()
        if not label:
            raise ValueError('Setup mode group label must not be empty')
        return label

    def _validateGroupId(self, groupId):
        if not isinstance(groupId, str):
            raise TypeError('Setup mode group id must be a string')
        groupId = groupId.strip()
        if not groupId:
            raise ValueError('Setup mode group id must not be empty')
        return groupId

    def _validateExistingGroupId(self, groupId):
        groupId = self._validateGroupId(groupId)
        if not any(
            group.get('id') == groupId for group in self.listSetupModeGroups()
        ):
            raise KeyError(f'Setup mode group "{groupId}" does not exist')
        return groupId

    @staticmethod
    def _groupIdFromLabel(label):
        groupId = re.sub(r'[^a-z0-9]+', '_', label.strip().lower()).strip('_')
        return groupId or 'group'

    def _assertJSONSerializable(self, state, componentName):
        try:
            json.dumps(state)
        except TypeError as e:
            raise TypeError(
                f'Setup mode state for "{componentName}" is not JSON-serializable: {e}'
            )

    def _nowIso(self):
        return datetime.datetime.now().astimezone().isoformat(timespec='seconds')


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
