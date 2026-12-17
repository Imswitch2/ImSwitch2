import math
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from uuid import uuid4
from qtpy import QtWidgets
from imswitch.imcommon.model.errortext import describeError
from imswitch.imcontrol.model import configfiletools
from imswitch.imcontrol.model.SetupInfo import RotatorNamedPositionInfo
from typing import List

from imswitch.imcommon.model import APIExport, initLogger
from imswitch.imcontrol.model import getWidgetStatePersistence
from imswitch.imcontrol.model.devices.status import (
    DeviceNotConnectedError, device_usable, not_connected_reason,
)
from ..setup_mode_bindings import (
    BindingItem, BindingSpec, ReferenceUnavailable, captureBinding,
    resolveBinding, unavailableBindingSpec,
    legacyBinding, legacyBindingView, editBinding, comparisonValues,
)
from ..setup_mode_apply_refusal import ComponentStateRefusal
from ..basecontrollers import (ImConWidgetController, StatefulComponentMixin, ComponentStateApplyMode,
                               SetupModeApplyPriority, SetupModeStateItemSpec)
from imswitch.imcontrol.model.managers.rotators.RotatorManager import RotatorCapabilities


def _capabilities(manager):
    capabilities = getattr(manager, 'capabilities', None)
    return capabilities if isinstance(capabilities, RotatorCapabilities) else RotatorCapabilities()


class RotatorController(ImConWidgetController, StatefulComponentMixin):
    """ Linked to RotatorWidget."""

    componentName = 'Rotator'
    stateSchemaVersion = 1
    legacyStateNames = ()
    setupModeCategory = 'beam_path'
    setupModeApplyPriority = SetupModeApplyPriority.BEAM_PATH
    setupModeHardwareCritical = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.__logger = initLogger(self, tryInheritParent=True)

        options = configfiletools.loadOptions()[0]
        self._calibrationSetupFile = Path(configfiletools.getSetupFilePath(options.setupFileName, options)).resolve()

        # Set up rotator in widget
        for name, manager in self._master.rotatorsManager:
            self._widget.addRotator(name, _capabilities(manager))
            if hasattr(manager, 'getNamedPositions'):
                self._widget.setNamedPositions(name, manager.getNamedPositions())

        self._widget.finishInitialization()
        self._widget.sigReadPositionClicked.connect(self._readFromWidget)
        self._widget.sigNamedPositionClicked.connect(self._moveNamedFromWidget)
        self._widget.sigNamedPositionEdit.connect(self._editNamedPosition)

        # Connect RotatorWidget signals
        self._widget.sigMoveRelClicked.connect(lambda name, dir: self._manualAction(name, self.moveRel, dir))
        self._widget.sigMoveAbsClicked.connect(lambda name: self._manualAction(name, self._moveAbsFromWidget))
        self._widget.sigSetZeroClicked.connect(lambda name: self._manualAction(name, self._zeroFromWidget))
        self._widget.sigSetSpeedClicked.connect(lambda name: self._manualAction(name, self.setSpeed))
        self._widget.sigStartContMovClicked.connect(lambda name: self._manualAction(name, self.startContMov))
        self._widget.sigStopContMovClicked.connect(lambda name: self._manualAction(name, self.stopContMov))

        # Connect commChannel signals
        self._commChannel.sigUpdateRotatorPosition.connect(lambda name: self.updatePosition(name))
        self._commChannel.sigSetSyncInMovementSettings.connect(lambda name, pos, rel_shift, enabled: self.setSyncInMovement(name, pos, rel_shift, enabled))

        # Lifecycle callbacks may run on the Hardware Status reconnect worker.
        # Refresh only the affected rotator positions on this controller's UI
        # thread; a shared Elliptec bus reconnect can affect several rows.
        self._deviceLifecycleListener = None
        lifecycleService = getattr(self._master, 'deviceLifecycleService', None)
        if lifecycleService is not None:
            self._deviceLifecycleListener = self._deviceLifecycleChanged
            lifecycleService.addListener(self._deviceLifecycleListener)

        for name, _ in self._master.rotatorsManager:
            self.updatePosition(name)
        self._refreshRotatorUsability()
        
        # Register for unified state persistence (canonical name)
        getWidgetStatePersistence().register('Rotator', self)
 
    def closeEvent(self):
        lifecycleService = getattr(self._master, 'deviceLifecycleService', None)
        listener = getattr(self, '_deviceLifecycleListener', None)
        if lifecycleService is not None and listener is not None:
            lifecycleService.removeListener(listener)
            self._deviceLifecycleListener = None

    def _deviceLifecycleChanged(self, result):
        affected = tuple(
            device_id
            for device_id in getattr(result, 'affected_device_ids', ())
            if getattr(device_id, 'kind', None) == 'rotator'
        )
        if not affected:
            return
        self._invokeOnControllerThreadIfNeeded(
            lambda: self._refreshLifecycleAffectedRotators(affected)
        )

    def _refreshLifecycleAffectedRotators(self, device_ids):
        known = {name for name, _ in self._master.rotatorsManager}
        names = tuple(d.name for d in device_ids if d.name in known)
        for name in names:
            self.updatePosition(name)
        self._refreshRotatorUsability(names)

    def _refreshRotatorUsability(self, names=None):
        """Grey out rotators that are not connected (absent at startup,
        unplugged, faulted) and enable the ones that are."""
        for name, manager in self._master.rotatorsManager:
            if names is not None and name not in names:
                continue
            usable = device_usable(manager)
            self._widget.setRotatorUsable(
                name, usable, '' if usable else not_connected_reason(manager))

    def _manualAction(self, name, action, *args):
        try:
            action(name, *args)
        except Exception as exc:
            self.__logger.warning(f'Rotator {name}: {exc}')
            self.updatePosition(name)
            self._refreshRotatorUsability((name,))

    def _readFromWidget(self, name):
        # Read only: no motion, no calibration edit, no manual target update.
        self._managerFor(name, 'positionReadback')
        try:
            return self.updatePosition(name)
        finally:
            self._refreshRotatorUsability((name,))

    def _moveNamedFromWidget(self, name, positionId):
        try:
            self.setRotatorNamedPosition(name, positionId)
        except Exception as exc:
            self.__logger.warning(f'Rotator {name}: {exc}')
            QtWidgets.QMessageBox.warning(self._widget, 'Rotator movement failed', describeError(exc, 'Rotator movement failed'))

    @APIExport(runOnUIThread=True)
    def getRotatorNamedPositions(self, name: str) -> dict:
        """List stable IDs, labels and calibrated angles of a rotator."""
        return {key: {'label': pos.label, 'angleDeg': pos.angleDeg}
                for key, pos in self._master.rotatorsManager[name].getNamedPositions().items()}

    @APIExport(runOnUIThread=True)
    def getCurrentRotatorNamedPosition(self, name: str) -> str | None:
        """Return the uniquely matched physical named position, if any."""
        return self._master.rotatorsManager[name].getCurrentNamedPosition()

    @APIExport(runOnUIThread=True)
    def setRotatorNamedPosition(self, name: str, positionId: str) -> None:
        """Move to a calibrated position and verify real hardware readback."""
        try:
            self._master.rotatorsManager[name].moveToNamedPosition(positionId)
        finally:
            self.updatePosition(name)
            self._refreshRotatorUsability((name,))

    def _saveNamedPositions(self, name, manager, positions):
        options = configfiletools.loadOptions()[0]
        target = Path(configfiletools.getSetupFilePath(options.setupFileName, options)).resolve()
        if target != self._calibrationSetupFile:
            raise RuntimeError('Active hardware setup changed; restart before editing calibration')
        candidate = manager.namedPositionInfo(positions)
        staged = replace(self._setupInfo, rotators={**self._setupInfo.rotators, name: candidate})
        configfiletools.saveSetupInfo(
            options, staged, sections=[('rotators', name, 'namedPositions')])
        # Publish only after successful atomic replacement. Caller holds reservation.
        self._setupInfo.rotators[name] = candidate
        manager._rotatorInfo = candidate
        self._widget.setNamedPositions(name, manager.getNamedPositions())
        self.updatePosition(name)

    def _editNamedPosition(self, name, action, key):
        manager = self._master.rotatorsManager[name]
        try:
            with manager.namedPositionTransaction():
                positions = manager.getNamedPositions()
                current = positions.get(key)
                if action != 'save' and current is None:
                    raise ValueError('Selected position no longer exists')
                if action in ('save', 'rename'):
                    label, ok = QtWidgets.QInputDialog.getText(
                        self._widget, 'Named position', 'Position name:',
                        text=current.label if action == 'rename' else '')
                    if not ok:
                        return
                    if action == 'save':
                        positions[uuid4().hex] = RotatorNamedPositionInfo(
                            label=label.strip(), angleDeg=manager.readCalibrationAngle())
                    else:
                        positions[key] = replace(current, label=label.strip())
                elif action == 'update':
                    angle = manager.readCalibrationAngle()
                    if not self._confirm('Update named position',
                                         f'{current.label}: {current.angleDeg:g}° → {angle:g}°?'):
                        return
                    positions[key] = replace(current, angleDeg=angle)
                elif action == 'delete':
                    if not self._confirm('Delete named position',
                                         f'Delete {current.label}? Setup modes or workflows referring to this ID may no longer work.'):
                        return
                    del positions[key]
                else:
                    raise ValueError(f'Unknown calibration action: {action}')
                self._saveNamedPositions(name, manager, positions)
        except Exception as exc:
            self.__logger.warning(f'Rotator {name}: {exc}')
            QtWidgets.QMessageBox.warning(self._widget, 'Calibration edit failed', describeError(exc, 'Calibration edit failed'))

    def _confirm(self, title, message):
        return QtWidgets.QMessageBox.question(
            self._widget, title, message,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No) == QtWidgets.QMessageBox.Yes

    def _zeroFromWidget(self, name):
        manager = self._managerFor(name, 'setZero')
        if manager.getNamedPositions() and not self._confirm(
                'Redefine zero?', 'Redefining zero may invalidate the calibrated angles of this rotator’s named positions. '
                'These positions may need to be recalibrated. Continue?'):
            return
        self.setZeroPos(name)

    def _moveAbsFromWidget(self, name):
        self.moveAbs(name, self._widget.getAbsPos(name))

    def moveRel(self, name, dir=1):
        dist = dir * self._widget.getRelStepSize(name)
        try:
            self._master.rotatorsManager[name].move_rel(dist)
        except DeviceNotConnectedError:
            self._refreshRotatorUsability((name,))
            raise
        self.updatePosition(name)

    @APIExport(runOnUIThread=True)
    def moveAbs(self, name: str, pos: float) -> None:
        """ Turns the rotator ``name`` to ``pos`` degrees: the older name of
        setRotatorPosition, kept for existing scripts. """
        self.setRotatorPosition(name, pos)

    @APIExport()
    def getRotatorNames(self) -> List[str]:
        """ Returns the names of all rotators (motorized rotation mounts),
        as the other rotator functions take them. """
        return [name for name, _ in self._master.rotatorsManager]

    @APIExport(runOnUIThread=True)
    def getRotatorPosition(self, name: str) -> float | None:
        """ Returns the angle of the rotator ``name`` in degrees, read from
        the mount, and shows it in the Rotator widget. Legacy managers
        without readback return their cached value; unavailable readback
        (including continuous rotation) returns None. """
        return self.updatePosition(name)

    @APIExport(runOnUIThread=True)
    def setRotatorPosition(self, name: str, degrees: float) -> None:
        """ Turns the rotator ``name`` to the angle ``degrees`` (the Rotator
        widget's **Abs**). Returns when the mount's manager does: the
        shipped managers wait for the move. """
        if not math.isfinite(degrees):
            raise ValueError('Angle must be finite')
        try:
            self._master.rotatorsManager[name].move_abs(degrees)
        except DeviceNotConnectedError:
            self._refreshRotatorUsability((name,))
            raise
        self.updatePosition(name)

    @APIExport(runOnUIThread=True)
    def moveRotator(self, name: str, degrees: float) -> None:
        """ Turns the rotator ``name`` by ``degrees`` from where it is, either
        way round (the Rotator widget's **+** and **-**, with any step). """
        if not math.isfinite(degrees):
            raise ValueError('Angle must be finite')
        try:
            self._master.rotatorsManager[name].move_rel(degrees)
        except DeviceNotConnectedError:
            self._refreshRotatorUsability((name,))
            raise
        self.updatePosition(name)

    def _managerFor(self, name, capability):
        manager = self._master.rotatorsManager[name]
        if not getattr(_capabilities(manager), capability):
            raise NotImplementedError(f'Rotator {name} does not support {capability}')
        return manager

    def setZeroPos(self, name):
        self._widget.setReachedPosition(name, None, physical=False)
        try:
            self._managerFor(name, 'setZero').set_zero_pos()
        finally:
            self.updatePosition(name)

    def setSpeed(self, name):
        manager = self._managerFor(name, 'setSpeed')
        manager.set_rot_speed(self._widget.getSpeed(name))

    def startContMov(self, name):
        self._managerFor(name, 'continuousRotation').start_cont_rot()
        self.updatePosition(name)

    def stopContMov(self, name):
        self._managerFor(name, 'continuousRotation').stop_cont_rot()
        self.updatePosition(name)

    def updatePosition(self, name):
        manager = self._master.rotatorsManager[name]
        caps = _capabilities(manager)
        moving = bool(getattr(manager, 'isContinuouslyRotating', False))
        usable = device_usable(manager)
        simulated = usable and bool(getattr(manager, 'isSimulated', False))
        pos = None
        if usable and not moving:
            try:
                value = manager.readPosition() if caps.positionReadback else manager.position
                if value is not None and math.isfinite(value):
                    pos = float(value)
            except Exception as exc:
                self.__logger.warning(f'Could not read rotator {name}: {exc}')
            # A failed read can itself change the backend/status (Elliptec).
            simulated = device_usable(manager) and bool(getattr(manager, 'isSimulated', False))
        self._widget.updatePosition(name, pos, verified=caps.positionReadback and not simulated,
                                    simulated=simulated, moving=moving)
        if hasattr(manager, 'matchNamedPosition'):
            physical = (pos is not None and caps.positionReadback and not simulated
                        and not moving and device_usable(manager))
            self._widget.setReachedPosition(name, manager.matchNamedPosition(pos) if physical else None,
                                            physical=physical)
        # Empty string is serializable in recordings and rejected by replay's
        # numeric validation. Do not retain a stale physical angle.
        sharedAttrs = getattr(self.__dict__.get('_commChannel'), 'sharedAttrs', None)
        if sharedAttrs is not None:
            try:
                sharedAttrs[(_attrCategory, name, _positionAttr)] = (
                    pos if pos is not None and caps.positionReadback and not simulated
                    and not moving and device_usable(manager) else '')
            except Exception:  # metadata must not break a move
                pass
        return pos

    def setSyncInMovement(self, name, pos, rel_shift, enabled):
        self._managerFor(name, 'syncInMovement').set_sync_in_set(pos, rel_shift, enabled)

    # Unified State Persistence / Setup Modes. Raw observations are never commands.
    _ITEM_FIELDS = {'position': 'position_source', 'step': 'step', 'speed': 'speed'}

    @staticmethod
    def _itemId(name, kind):
        return f'rotator/{name}/{kind}'

    @classmethod
    def _parseItem(cls, item):
        if isinstance(item, str) and item.startswith('rotator/'):
            name, _, kind = item[len('rotator/'):].rpartition('/')
            if name and kind in cls._ITEM_FIELDS:
                return name, kind
        raise ValueError(f'Unknown rotator setup item {item!r}')

    def getSetupModeStateItems(self):
        items = []
        for name, manager in self._master.rotatorsManager:
            caps = _capabilities(manager)
            if caps.positionReadback:
                items.append(SetupModeStateItemSpec(
                    id=self._itemId(name, 'position'), label=f'{name} — Position',
                    section='Positions', description='Fixed angle or follow the current calibration.',
                    editor={'kind': 'scalar_binding', 'binding': True, 'unit': '°', 'decimals': 9,
                            'minimum': -1e9, 'maximum': 1e9,
                            'choices': [{'label': p.label, 'value': key}
                                        for key, p in manager.getNamedPositions().items()]},
                ))
            items.append(SetupModeStateItemSpec(
                id=self._itemId(name, 'step'), label=f'{name} — Step', section='Manual settings',
                editor={'kind': 'float', 'minimum': 0, 'maximum': 1e9, 'decimals': 9, 'unit': '°'},
            ))
            if caps.setSpeed:
                items.append(SetupModeStateItemSpec(
                    id=self._itemId(name, 'speed'), label=f'{name} — Speed', section='Manual settings',
                    description='Manual speed entry only; does not issue Set Speed.',
                    editor={'kind': 'int', 'minimum': 0, 'maximum': 2147483647, 'unit': ' mrpm'},
                ))
        return items

    def getComponentState(self) -> dict:
        state = {'rotators': {}}
        for name, manager in self._master.rotatorsManager:
            row = state['rotators'][name] = {}
            if _capabilities(manager).setSpeed:
                try:
                    row['speed'] = self._widget.getSpeed(name)
                except Exception as e:
                    self.__logger.debug(f'Could not save speed for rotator {name}: {e}')
            try:
                row['step'] = self._widget.getRelStepSize(name)
            except Exception as e:
                self.__logger.debug(f'Could not save step size for rotator {name}: {e}')
            if _capabilities(manager).positionReadback:
                try:
                    angle = manager.readVerifiedAngle()
                    if isinstance(angle, (int, float)) and not isinstance(angle, bool) and math.isfinite(angle):
                        row['angleDeg'] = float(angle)
                except Exception as e:
                    self.__logger.debug(f'Could not observe rotator {name}: {e}')
        return state

    @staticmethod
    def _resolvePositionSource(manager, source):
        resolved = resolveBinding(RotatorController._canonicalPosition(source),
                                  RotatorController._positionSpec(manager))
        if not resolved.available:
            raise ValueError(resolved.reason)
        return resolved.value

    @staticmethod
    def _canonicalPosition(source):
        return legacyBinding(source, valueKey='angleDeg', referenceKey='positionId')

    @staticmethod
    def _positionSpec(manager):
        def reference(key):
            if not _capabilities(manager).positionReadback:
                raise ValueError('Position readback is unsupported')
            positions = manager.getNamedPositions()
            if key not in positions:
                raise ReferenceUnavailable(f'Named position {key!r} is unavailable')
            return positions[key].angleDeg
        def normalize(angle):
            if not _capabilities(manager).positionReadback:
                raise ValueError('Position readback is unsupported')
            if isinstance(angle, bool) or not isinstance(angle, (int, float)) or not math.isfinite(angle):
                raise ValueError('Fixed angle must be a finite number')
            return float(angle)
        return BindingSpec(reference, normalize, manager._withinTolerance)

    def prepareSetupModeState(self, fullState, *, captureOptions=None, previousState=None):
        # Read-only semantic view used by the existing comparison machinery.
        state, _ = self.prepareScopedSetupModeState(
            fullState, previousState=previousState, selectedItems=None,
            captureOptions=captureOptions)
        return state

    def prepareScopedSetupModeState(self, fullState, *, captureOptions=None,
                                    previousState=None, selectedItems=None):
        """Convert fresh observations to intent; report omissions separately.

        No hardware access here. Only the effective capture scope can generate
        position warnings. Existing Follow bindings are never recaptured.
        """
        old = (previousState or {}).get('rotators') or {}
        raw = (fullState or {}).get('rotators') or {}
        result = {'rotators': {}}
        warnings = []
        selected = None if selectedItems is None else set(selectedItems)
        known = dict(self._master.rotatorsManager)
        for name, manager in known.items():
            row = raw.get(name, {})
            target = {field: deepcopy(row[field]) for field in ('step', 'speed') if field in row}
            prior = old.get(name, {}).get('position_source')
            if (selected is None or self._itemId(name, 'position') in selected) and (
                    _capabilities(manager).positionReadback or prior is not None):
                angle = row.get('angleDeg')
                options = (captureOptions or {}).get('bindings', {}).get(self._itemId(name, 'position'), {})
                previous = self._canonicalPosition(prior) if prior is not None else None
                kind = options.get('kind', previous['kind'] if previous else 'fixed')
                if kind == 'follow' or (isinstance(angle, (int, float)) and not isinstance(angle, bool) and math.isfinite(angle)):
                    target['position_source'] = captureBinding(angle, self._positionSpec(manager),
                                                              previousBinding=previous, **options)
                    effective = resolveBinding(target['position_source'], self._positionSpec(manager))
                    warnings.extend(f'Rotator "{name}": {w}' for w in effective.warnings)
                    if not effective.available:
                        warnings.append(f'Rotator "{name}": {effective.reason}')
                else:
                    warnings.append(f'Rotator "{name}": current physical angle unavailable; '
                                    + ('retaining saved position.' if prior is not None else 'position not captured.'))
                    if prior is not None:
                        target['position_source'] = deepcopy(prior)
            if target:
                result['rotators'][name] = target
        # Preserve historical bindings for absent devices on Update; no new target is invented.
        for name, row in old.items():
            if name not in known and 'position_source' in row and (
                    selected is None or self._itemId(name, 'position') in selected):
                result['rotators'][name] = {'position_source': deepcopy(row['position_source'])}
                warnings.append(f'Rotator "{name}" unavailable; retaining saved position.')
        if selectedItems is not None:
            result = self.selectSetupModeStateItems(result, selectedItems=selectedItems)
            missing = selected - self.getSetupModeStateItemValues(result).keys()
            if missing:
                raise ValueError('No captured value for ' + ', '.join(sorted(missing)))
        return result, warnings

    def getSetupModeStateItemValues(self, state):
        return {self._itemId(name, kind): (legacyBindingView(self._canonicalPosition(row[field]),
                    valueKey='angleDeg', referenceKey='positionId') if kind == 'position' else deepcopy(row[field]))
                for name, row in ((state or {}).get('rotators') or {}).items()
                for kind, field in self._ITEM_FIELDS.items() if field in row}

    def selectSetupModeStateItems(self, state, *, selectedItems, previousState=None):
        result = {'rotators': {}}
        source = (state or {}).get('rotators') or {}
        for item in selectedItems:
            name, kind = self._parseItem(item)
            field = self._ITEM_FIELDS[kind]
            if field in source.get(name, {}):
                result['rotators'].setdefault(name, {})[field] = deepcopy(source[name][field])
        return result

    def patchSetupModeStateItemValues(self, state, values):
        patched = deepcopy(state or {})
        known = dict(self._master.rotatorsManager)
        for item, value in values.items():
            name, kind = self._parseItem(item)
            if name not in known:
                raise ValueError(f'Unknown rotator "{name}"')
            manager = known[name]
            if kind == 'position':
                prior = (patched.get('rotators') or {}).get(name, {}).get('position_source')
                value = editBinding(self._canonicalPosition(value), self._positionSpec(manager),
                                    previousBinding=self._canonicalPosition(prior) if prior else None)
            elif kind == 'step':
                if (isinstance(value, bool) or not isinstance(value, (int, float))
                        or not math.isfinite(value) or not 0 <= value <= 1e9):
                    raise ValueError('Invalid step size')
                value = float(value)
            elif kind == 'speed':
                if (not _capabilities(manager).setSpeed or isinstance(value, bool)
                        or not isinstance(value, int) or not 0 <= value <= 2147483647):
                    raise ValueError('Invalid or unsupported speed')
            row = patched.setdefault('rotators', {}).setdefault(name, {})
            row[self._ITEM_FIELDS[kind]] = deepcopy(value)
            row.pop('angleDeg', None)
        return patched

    def mergeSetupModeState(self, oldState, candidateState, *, selectedParts=None):
        if selectedParts is None:
            return deepcopy(candidateState)
        merged = deepcopy(oldState or {'rotators': {}})
        projected = self.selectSetupModeStateItems(candidateState, selectedItems=selectedParts)
        for name, row in projected['rotators'].items():
            merged.setdefault('rotators', {}).setdefault(name, {}).update(row)
        return merged

    def requiresSetupModeRevalidation(self, state, *, selectedItems=None):
        if selectedItems is not None:
            return any(self._parseItem(item)[1] == 'position' for item in selectedItems)
        return any('position_source' in row for row in (state.get('rotators') or {}).values())

    def getSetupModeBindingItems(self, state):
        known = dict(self._master.rotatorsManager)
        return {self._itemId(name, 'position'): BindingItem(
                    self._canonicalPosition(row['position_source']),
                    self._positionSpec(known[name]) if name in known else
                    unavailableBindingSpec(f'Rotator {name} is unavailable'))
                for name, row in ((state or {}).get('rotators') or {}).items()
                if 'position_source' in row}

    def getSetupModeObservedItemValues(self, rawState):
        values = self.getSetupModeStateItemValues(rawState)
        for name, row in ((rawState or {}).get('rotators') or {}).items():
            if 'angleDeg' in row:
                values[self._itemId(name, 'position')] = row['angleDeg']
        return values

    def getSetupModeComparisonValues(self, savedState, liveState):
        return comparisonValues(self.getSetupModeBindingItems(savedState),
                                self.getSetupModeObservedItemValues(liveState),
                                self.getSetupModeStateItemValues(savedState))

    def applySetupModeState(self, state, *, applyMode, selectedItems=None):
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        projected = self.selectSetupModeStateItems(state, selectedItems=selectedItems)
        warnings = []
        if applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY:
            present = self.getSetupModeStateItemValues(projected)
            warnings.extend(ComponentStateRefusal(f'No saved value for {item}.', operation=item)
                            for item in selectedItems if item not in present)
        return warnings + self.applyComponentState(projected, applyMode=applyMode)

    def applyComponentState(self, state, *, applyMode):
        warnings = []
        known = dict(self._master.rotatorsManager)
        namedApply = applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY

        def refusal(message, **context):
            return ComponentStateRefusal(message, **context) if namedApply else message
        for name, row in (state.get('rotators') or {}).items():
            manager = known.get(name)
            if manager is None:
                warnings.append(refusal(f'Rotator "{name}" not present in current setup; skipped.',
                                        device=name, code="device_unavailable"))
                continue
            if namedApply and 'position_source' in row and not device_usable(manager):
                warnings.append(refusal(f'Rotator "{name}" is unavailable.', device=name,
                                        operation='position', code='device_unavailable'))
                continue
            if 'speed' in row and _capabilities(manager).setSpeed:
                try:
                    self._widget.setSpeed(name, row['speed'])
                except Exception as e:
                    warnings.append(refusal(f'Failed to restore speed for rotator "{name}": {e}',
                                            device=name, operation="speed"))
            if 'step' in row:
                try:
                    self._widget.setRelStepSize(name, str(row['step']))
                except Exception as e:
                    warnings.append(refusal(f'Failed to restore step size for rotator "{name}": {e}',
                                            device=name, operation="step"))
            if applyMode != ComponentStateApplyMode.SETUP_MODE_APPLY or 'position_source' not in row:
                continue
            try:
                binding = self._canonicalPosition(row['position_source'])
                effective = resolveBinding(binding, self._positionSpec(manager))
                if not effective.available:
                    warnings.append(refusal(f'Failed to move rotator "{name}": {effective.reason}',
                                            device=name, operation='position'))
                    continue
                warnings.extend(f'Rotator "{name}": {w}' for w in effective.warnings)
                if binding['kind'] == 'follow' and not effective.warnings:
                    manager.moveToNamedPosition(binding['reference'])
                else:
                    manager.moveToVerifiedAngle(effective.value)
            except Exception as e:
                warnings.append(refusal(f'Failed to move rotator "{name}": {e}', device=name,
                                        operation="position", code="device_unavailable"
                                        if isinstance(e, DeviceNotConnectedError) else None))
            finally:
                try:
                    self.updatePosition(name)
                    self._refreshRotatorUsability((name,))
                except Exception as e:
                    self.__logger.warning(f'Could not refresh rotator {name}: {e}')
        return warnings

    def describeComponentState(self, state):
        summaries = []
        known = dict(self._master.rotatorsManager)
        for name, row in sorted((state.get('rotators') or {}).items()):
            fields = []
            if 'position_source' in row:
                source = self._canonicalPosition(row['position_source'])
                try:
                    manager = known[name]
                    angle = self._resolvePositionSource(manager, source)
                    if source['kind'] == 'follow':
                        label = manager.getNamedPositions()[source['reference']].label
                        fields.append(f'Follow {label} ({angle:g}°)')
                    else:
                        fields.append(f'Fixed {angle:g}°')
                except Exception:
                    fields.append(f'Unavailable position: {source}')
            if 'step' in row:
                fields.append(f'step={row["step"]}°')
            if 'speed' in row:
                fields.append(f'speed={row["speed"]} mrpm')
            if fields:
                summaries.append(f'    {name}: ' + ', '.join(fields))
        return summaries or ['  no rotator settings saved']

    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None = None
    ) -> list[dict]:
        """Identify potential hazards in saved rotator state.
        
        No additional rotator interlock or hazard policy; preserve beam-path warnings.
        
        Args:
            state: Dict returned by getComponentState()
            applyMode: STARTUP_RESTORE or SETUP_MODE_APPLY
            context: Optional consumer-provided context (unused)
        
        Returns:
            Empty list (no hazards)
        """
        return []


_attrCategory = 'Rotator'
_positionAttr = 'Position'


# Copyright (C) 2020-2021 ImSwitch developers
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
