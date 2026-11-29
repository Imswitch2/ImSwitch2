import math
from typing import List

from imswitch.imcommon.model import APIExport, initLogger
from imswitch.imcontrol.model import getWidgetStatePersistence
from imswitch.imcontrol.model.devices.status import (
    DeviceNotConnectedError, device_usable, not_connected_reason,
)
from ..basecontrollers import ImConWidgetController, StatefulComponentMixin, ComponentStateApplyMode
from imswitch.imcontrol.model.managers.rotators.RotatorManager import RotatorCapabilities


def _capabilities(manager):
    capabilities = getattr(manager, 'capabilities', None)
    return capabilities if isinstance(capabilities, RotatorCapabilities) else RotatorCapabilities()


class RotatorController(ImConWidgetController, StatefulComponentMixin):
    """ Linked to RotatorWidget."""

    componentName = 'Rotator'
    stateSchemaVersion = 1
    legacyStateNames = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.__logger = initLogger(self, tryInheritParent=True)

        # Set up rotator in widget
        for name, manager in self._master.rotatorsManager:
            self._widget.addRotator(name, _capabilities(manager))

        # Connect RotatorWidget signals
        self._widget.sigMoveRelClicked.connect(lambda name, dir: self._manualAction(name, self.moveRel, dir))
        self._widget.sigMoveAbsClicked.connect(lambda name: self._manualAction(name, self._moveAbsFromWidget))
        self._widget.sigSetZeroClicked.connect(lambda name: self._manualAction(name, self.setZeroPos))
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
        self._managerFor(name, 'setZero').set_zero_pos()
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
        return pos

    def setSyncInMovement(self, name, pos, rel_shift, enabled):
        self._managerFor(name, 'syncInMovement').set_sync_in_set(pos, rel_shift, enabled)

    # Unified State Persistence Interface (StatefulComponentMixin)
    
    def getComponentState(self) -> dict:
        """Snapshot current rotator speed and step size settings.
        
        Returns speed and step size per rotator.
        Does NOT include continuous rotation state or current position — those
        are hardware state, not UI settings.
        
        Returns:
            {
                'rotators': {
                    name: {
                        'speed': int,
                        'step': float
                    },
                    ...
                }
            }
        """
        state = {'rotators': {}}
        
        for name, manager in self._master.rotatorsManager:
            state['rotators'][name] = {}
            if _capabilities(manager).setSpeed:
                try:
                    state['rotators'][name]['speed'] = self._widget.getSpeed(name)
                except Exception as e:
                    self.__logger.debug(f'Could not save speed for rotator {name}: {e}')
            
            try:
                state['rotators'][name]['step'] = self._widget.getRelStepSize(name)
            except Exception as e:
                self.__logger.debug(f'Could not save step size for rotator {name}: {e}')
        
        return state
    
    def applyComponentState(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode
    ) -> list[str]:
        """Restore rotator speed and step size settings from a snapshot.
        
        IDENTICAL behavior in both STARTUP_RESTORE and SETUP_MODE_APPLY:
        - Restore speed setting per rotator
        - Restore step size per rotator
        
        NEVER (in either mode):
        - Rotate to a saved position
        - Start continuous rotation
        - Activate hardware
        
        Per spec Section 0 D2: settings only, never activation.
        
        Args:
            state: Dict returned by getComponentState()
            applyMode: STARTUP_RESTORE or SETUP_MODE_APPLY (no behavioral difference)
        
        Returns:
            List of warning strings (empty if fully successful)
        """
        warnings = []
        rotators_state = state.get('rotators', {})
        known_rotators = {name for name, _ in self._master.rotatorsManager}
        
        for name, rotator_state in rotators_state.items():
            if name not in known_rotators:
                warnings.append(f'Rotator "{name}" not present in current setup; skipped.')
                continue
            
            if 'speed' in rotator_state and _capabilities(self._master.rotatorsManager[name]).setSpeed:
                try:
                    self._widget.setSpeed(name, rotator_state['speed'])
                except Exception as e:
                    warnings.append(f'Failed to restore speed for rotator "{name}": {e}')
            
            if 'step' in rotator_state:
                try:
                    self._widget.setRelStepSize(name, str(rotator_state['step']))
                except Exception as e:
                    warnings.append(f'Failed to restore step size for rotator "{name}": {e}')
        
        return warnings
    
    def describeComponentState(self, state: dict) -> list[str]:
        """Generate human-readable summary of saved rotator settings.
        
        Args:
            state: Dict returned by getComponentState()
        
        Returns:
            List of formatted strings suitable for setup-mode inspector
        """
        rotators_state = state.get('rotators', {})
        if not rotators_state:
            return ['  no rotator settings saved']
        
        summaries = ['  settings:']
        for name in sorted(rotators_state.keys()):
            rotator_state = rotators_state[name]
            speed = rotator_state.get('speed', 'N/A')
            step = rotator_state.get('step', 'N/A')
            summaries.append(f'    {name}: speed={speed}, step={step}°')
        
        return summaries
    
    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None = None
    ) -> list[dict]:
        """Identify potential hazards in saved rotator state.
        
        Rotator speed and step settings have no hazards (they do not rotate).
        
        Args:
            state: Dict returned by getComponentState()
            applyMode: STARTUP_RESTORE or SETUP_MODE_APPLY
            context: Optional consumer-provided context (unused)
        
        Returns:
            Empty list (no hazards)
        """
        return []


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
