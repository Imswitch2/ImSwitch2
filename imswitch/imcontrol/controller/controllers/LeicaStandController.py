import time

from imswitch.imcontrol.model import configfiletools
from imswitch.imcontrol.model.workflows.leica_settling_preferences import (
    LeicaSettlingPreferences, load_preferences, save_preferences,
)

from qtpy import QtCore
from imswitch.imcommon.model import APIExport, initLogger
from imswitch.imcontrol.model import getWidgetStatePersistence
from ..setup_mode_apply_refusal import ComponentStateRefusal
from imswitch.imcontrol.controller.basecontrollers import (
    ComponentStateApplyMode,
    ImConWidgetController,
    SetupModeApplyPriority,
    SetupModeStateItemSpec,
    SetupModeComponentApplyResult,
    StatefulComponentMixin,
)


class LeicaStandController(StatefulComponentMixin, ImConWidgetController):
    """Click-driven controller for LeicaStandWidget.

    Setup-mode application intentionally reuses the same high-level stand
    transitions as normal widget interaction.  A saved FLUO/CS state therefore
    restores the same cube, port, diaphragm and shutter behavior instead of
    using a second setup-mode-only hardware sequence.
    """

    # StatefulComponentMixin attributes
    componentName = 'LeicaStand'
    stateSchemaVersion = 1
    legacyStateNames = ()
    setupModeCategory = 'microscope_stand'
    setupModeApplyPriority = SetupModeApplyPriority.MICROSCOPE_STAND
    setupModeHardwareCritical = True

    FLUO_SHUTTER_DELAY_MS = 800  # default; configurable at runtime
    STAND_MODE_ITEM = 'stand/mode'
    FLUO_CUBE_ITEM = 'stand/fluorescence_cube'
    PORT_ITEM = 'stand/port'
    # Historical saved combined item remains readable, but is no longer
    # offered as a selectable control in new group/preset configurations.
    FLUO_CONFIG_ITEM = 'stand/fluorescence_configuration'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self, tryInheritParent=True)

        self._manager = None
        self._last_selected_fluo_cube_name = None
        self._current_mode = "FLUO"
        self._deviceLifecycleListener = None
        self._current_port_side = "Left"
        self._settle_token = 0
        self._illumination_intended_on = True
        try:
            self._setup_name = str(configfiletools.loadOptions()[0] or 'default')
            self._settling = load_preferences(self._setup_name)
        except (ValueError, OSError, TypeError) as error:
            self.__logger.warning(f'Using default Leica settling settings: {error}')
            self._setup_name = getattr(self, '_setup_name', 'default')
            self._settling = LeicaSettlingPreferences()
        self._widget.sigSettlingSettingsRequested.connect(self.configureSettling)

        stand_manager = getattr(self._master, "standManager", None)

        if stand_manager is None:
            self._widget.setConnected(False)
            return

        if getattr(stand_manager, "mocker", False):
            self._widget.setConnected(False)
            return

        # Use the public StandManager capability facade. The concrete Leica
        # driver remains behind StandManager and can share its hardware layer
        # with the Leica Z positioner without controller coupling.
        self._manager = stand_manager

        self._cube_slot_to_name = self._manager.getAvailableCubes()
        self._cube_name_to_slot = {
            name: slot for slot, name in self._cube_slot_to_name.items()
        }

        self._connect_widget_signals()
        self._init_widget()

        lifecycleService = getattr(self._master, "deviceLifecycleService", None)
        if lifecycleService is not None:
            self._deviceLifecycleListener = self._deviceLifecycleChanged
            lifecycleService.addListener(self._deviceLifecycleListener)

        # Register with unified state persistence (only reached when a usable
        # manager is present — mock/disconnected paths return early above).
        getWidgetStatePersistence().register('LeicaStand', self)

    def closeEvent(self):
        self._cancelPendingSettling()
        lifecycleService = getattr(self._master, "deviceLifecycleService", None)
        listener = getattr(self, "_deviceLifecycleListener", None)
        if lifecycleService is not None and listener is not None:
            lifecycleService.removeListener(listener)
            self._deviceLifecycleListener = None

    def _deviceLifecycleChanged(self, result):
        affected = tuple(getattr(result, "affected_device_ids", ()))
        if not any(
            getattr(device_id, "kind", None) == "stand"
            and getattr(device_id, "name", None) == "Microscope stand"
            for device_id in affected
        ):
            return

        self._invokeOnControllerThreadIfNeeded(self._refreshLifecycleConnectionState)

    def _refreshLifecycleConnectionState(self):
        if self._manager is None or not self._manager.isConnected():
            self._cancelPendingSettling()
        if self._manager is None:
            self._widget.setConnected(False)
            return
        self._widget.setConnected(self._manager.isConnected())

    # ── Setup-mode component interface ──────────────────────────────────── #

    def getComponentState(self) -> dict:
        """Snapshot the stand state needed to reproduce normal widget behavior."""
        return {
            "mode": self._current_mode,
            "lastSelectedFluoCubeName": self._last_selected_fluo_cube_name,
            "portSide": self._current_port_side,
        }

    # Cube and port are separate Setup Mode controls. Stand mode transitions
    # still have their normal physical side effects (notably CS selecting Left).
    # Historical paired payloads remain compatible internally.
    def getSetupModeStateItems(self):
        cubes = [
            {'label': name, 'value': name}
            for name in sorted(getattr(self, '_cube_name_to_slot', {}))
            if name != 'EMP_BF'
        ]
        return [
            SetupModeStateItemSpec(
                id=self.STAND_MODE_ITEM, label='Stand mode (FLUO / CS)',
                section='Leica stand',
                description='Mode switching also selects an optical cube; CS resets the port to Left.',
                editor={'kind': 'enum', 'choices': [
                    {'label': 'FLUO', 'value': 'FLUO'},
                    {'label': 'CS', 'value': 'CS'},
                ]},
            ),
            SetupModeStateItemSpec(
                id=self.FLUO_CUBE_ITEM, label='Fluorescence cube',
                section='Leica stand',
                description='Requires FLUO; changes the cube without changing the port.',
                editor={'kind': 'enum', 'choices': cubes} if cubes else None,
            ),
            SetupModeStateItemSpec(
                id=self.PORT_ITEM, label='Port (Left / Right)',
                section='Leica stand',
                description='Changes only the port, in either FLUO or CS mode.',
                editor={'kind': 'enum', 'choices': [
                    {'label': 'Left', 'value': 'Left'},
                    {'label': 'Right', 'value': 'Right'},
                ]},
            ),
        ]

    def selectSetupModeStateItems(self, state: dict, *, selectedItems: list[str],
                                  previousState: dict | None = None) -> dict:
        source = state or {}
        selected = set(selectedItems)
        result = {}
        if self.STAND_MODE_ITEM in selected and 'mode' in source:
            result['mode'] = source['mode']
        if (self.FLUO_CUBE_ITEM in selected or self.FLUO_CONFIG_ITEM in selected):
            if 'lastSelectedFluoCubeName' in source:
                result['lastSelectedFluoCubeName'] = source['lastSelectedFluoCubeName']
        if (self.PORT_ITEM in selected or self.FLUO_CONFIG_ITEM in selected):
            if 'portSide' in source:
                result['portSide'] = source['portSide']
        return result

    def getSetupModeStateItemValues(self, state: dict) -> dict[str, object]:
        state = state or {}
        result = {}
        if 'mode' in state:
            result[self.STAND_MODE_ITEM] = state['mode']
        if 'lastSelectedFluoCubeName' in state:
            result[self.FLUO_CUBE_ITEM] = state['lastSelectedFluoCubeName']
        if 'portSide' in state:
            result[self.PORT_ITEM] = state['portSide']
        if 'lastSelectedFluoCubeName' in state or 'portSide' in state:
            cube = state.get('lastSelectedFluoCubeName') or '—'
            port = state.get('portSide') or '—'
            result[self.FLUO_CONFIG_ITEM] = f'{cube} · {port}'
        return result

    def patchSetupModeStateItemValues(self, state: dict, values: dict[str, object]) -> dict:
        updated = dict(state or {})
        for name, value in values.items():
            if name == self.STAND_MODE_ITEM:
                if value not in ('FLUO', 'CS'):
                    raise ValueError('Invalid Leica stand mode')
                updated['mode'] = value
            elif name == self.FLUO_CUBE_ITEM:
                if value not in getattr(self, '_cube_name_to_slot', {}) or value == 'EMP_BF':
                    raise ValueError(f'Unknown fluorescence cube {value!r}')
                updated['lastSelectedFluoCubeName'] = value
            elif name == self.PORT_ITEM:
                if value not in ('Left', 'Right'):
                    raise ValueError(f'Invalid Leica port {value!r}')
                updated['portSide'] = value
            else:
                raise ValueError(f'Leica setup-mode value {name!r} is not editable')
        return updated

    def applySetupModeState(self, state: dict, *, applyMode: ComponentStateApplyMode,
                            selectedItems=None):
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        selected = set(selectedItems)
        supported = {self.STAND_MODE_ITEM, self.FLUO_CUBE_ITEM,
                     self.PORT_ITEM, self.FLUO_CONFIG_ITEM}
        unknown = selected - supported
        if unknown:
            return SetupModeComponentApplyResult(
                failed=True, failureReason=f'Unknown Leica controls: {sorted(unknown)}')

        mode_selected = self.STAND_MODE_ITEM in selected
        cube_selected = bool(selected & {self.FLUO_CUBE_ITEM, self.FLUO_CONFIG_ITEM})
        port_selected = bool(selected & {self.PORT_ITEM, self.FLUO_CONFIG_ITEM})
        if applyMode == ComponentStateApplyMode.STARTUP_RESTORE:
            # Only restore the selected remembered values; never move hardware.
            remembered = {}
            if cube_selected:
                remembered['lastSelectedFluoCubeName'] = (state or {}).get('lastSelectedFluoCubeName')
            if port_selected:
                remembered['portSide'] = (state or {}).get('portSide')
            self._restoreRememberedFluorescence(remembered)
            return []
        if self._manager is None or not self._manager.isConnected():
            return SetupModeComponentApplyResult(
                failed=True, failureReason='Leica stand is disconnected',
                failures=(ComponentStateRefusal('Leica stand is disconnected',
                                                code='device_unavailable'),))
        try:
            state = state or {}
            name = port = None
            if cube_selected:
                name = state.get('lastSelectedFluoCubeName')
                if name not in self._cube_name_to_slot or name == 'EMP_BF':
                    raise ValueError(f'Unknown fluorescence cube {name!r}')
            if port_selected:
                port = state.get('portSide')
                if port not in ('Left', 'Right'):
                    raise ValueError(f'Invalid Leica port {port!r}')
            mode = state.get('mode') if mode_selected else self._current_mode
            if cube_selected and mode != 'FLUO':
                raise ValueError('Fluorescence cube requires FLUO; '
                                 'add a Requires dependency establishing FLUO')
            if mode_selected:
                if mode == 'FLUO':
                    if cube_selected:
                        self._last_selected_fluo_cube_name = name
                        self._widget.setCurrentCube(name)
                    self._performFluoModeTransition(
                        raiseOnError=True, waitForShutter=True,
                        portSide=port if port_selected else None,
                    )
                elif mode == 'CS':
                    self._performCSModeTransition(
                        raiseOnError=True, waitForCompletion=True,
                        portSide=port if port_selected else None,
                    )
                else:
                    raise ValueError(f'Invalid Leica stand mode: {mode!r}')
            elif cube_selected:
                # If only Cube is owned, leave port untouched. If both are
                # owned, do one movement/settle sequence for the pair.
                self._applyFluoConfiguration(
                    name, port, wait=True, setPort=port_selected,
                )
            elif port_selected:
                # Port is meaningful in either mode and need not select a cube.
                restore = self._current_mode == 'FLUO' and self._shutterWasOn()
                self._cancelPendingSettling()
                self.setPortSideByName(port, raiseOnError=True)
                self._settleMovement(blocking=True, restore_shutter=restore)
        except Exception as error:
            return SetupModeComponentApplyResult(
                failed=True, failureReason=f'Leica stand control failed: {error}',
                failures=(ComponentStateRefusal(f'Leica stand control failed: {error}',
                    operation='+'.join(sorted(selected))),))
        return []

    def _restoreRememberedFluorescence(self, state):
        cube = (state or {}).get('lastSelectedFluoCubeName')
        if cube in getattr(self, '_cube_name_to_slot', {}):
            self._last_selected_fluo_cube_name = cube
            self._widget.setCurrentCube(cube)
        port = (state or {}).get('portSide')
        if port in ('Left', 'Right'):
            self._current_port_side = port
            self._widget.setCurrentPortSide(port)

    def applyComponentState(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
    ) -> list[str]:
        """Restore stand state from a snapshot.

        STARTUP_RESTORE:
        - Does NOT actuate the stand.
        - Restores harmless remembered cube/port selections.
        - Warns if the saved physical mode differs from the tracked mode.

        SETUP_MODE_APPLY:
        - Restores saved FLUO cube and port selections when present.
        - Uses the same high-level FLUO/CS transition implementation as widget
          interaction, with fail-fast manager calls so hardware errors are
          surfaced as setup-mode warnings.

        Returns:
            List of warning strings (empty if fully successful).
        """
        def refusal(message, **context):
            if applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY:
                return ComponentStateRefusal(message, **context)
            return message

        if not isinstance(state, dict):
            return [refusal("Saved Leica stand state is not a dictionary.")]

        warnings = []
        mode = state.get("mode")
        cube_name = state.get("lastSelectedFluoCubeName")
        port_side = state.get("portSide")

        valid_cube = None
        if cube_name is not None:
            cube_name_to_slot = getattr(self, "_cube_name_to_slot", {})
            if cube_name not in cube_name_to_slot:
                warnings.append(refusal(
                    f'Leica fluorescence cube "{cube_name}" is not available.', operation="cube"
                ))
            else:
                valid_cube = cube_name

        valid_port = None
        if port_side is not None:
            if port_side not in ("Left", "Right"):
                warnings.append(refusal(
                    f'Unknown Leica stand port side "{port_side}".', operation="port"
                ))
            else:
                valid_port = port_side

        if mode not in ("FLUO", "CS"):
            warnings.append(refusal(
                f'Unknown Leica stand mode "{mode}"; stand not switched.', operation="mode"
            ))
            return warnings

        if applyMode == ComponentStateApplyMode.STARTUP_RESTORE:
            if valid_cube is not None:
                self._last_selected_fluo_cube_name = valid_cube
                self._widget.setCurrentCube(valid_cube)

            if valid_port is not None:
                self._current_port_side = valid_port
                self._widget.setCurrentPortSide(valid_port)

            if mode != self._current_mode:
                warnings.append(
                    f'Leica stand not switched at startup: '
                    f'current mode={self._current_mode}, saved mode={mode}.'
                )
            return warnings

        if self._manager is None:
            return warnings + [refusal("Leica stand is not available.", code="device_unavailable")]

        if not self._manager.isConnected():
            self._widget.setConnected(False)
            return warnings + [refusal("Leica stand is not connected.", code="device_unavailable")]

        # Restore the selected FLUO cube before the mode transition because the
        # FLUO transition itself consumes this selection.
        if valid_cube is not None:
            self._last_selected_fluo_cube_name = valid_cube
            self._widget.setCurrentCube(valid_cube)

        try:
            if mode == "FLUO":
                self._performFluoModeTransition(
                    raiseOnError=True, waitForShutter=True, portSide=valid_port,
                )
            else:  # mode == "CS"
                self._performCSModeTransition(
                    raiseOnError=True, waitForCompletion=True, portSide=valid_port,
                )
        except Exception as e:
            self.__logger.error(f"Failed to switch Leica stand to {mode}: {e}")
            self._widget.setConnected(self._manager.isConnected())
            warnings.append(refusal(f"Failed to switch Leica stand to {mode}: {e}", operation="mode"))
            return warnings

        self._widget.setConnected(self._manager.isConnected())
        return warnings

    def describeComponentState(self, state: dict) -> list[str]:
        """Human-readable summary of a saved stand state."""
        state = state or {}
        mode = state.get("mode")
        lines = [f"Stand: {mode}" if mode in ("FLUO", "CS") else "Stand: unknown"]

        cube_name = state.get("lastSelectedFluoCubeName")
        if cube_name:
            lines.append(f"Fluorescence cube: {cube_name}")

        port_side = state.get("portSide")
        if port_side:
            lines.append(f"Port: {port_side}")

        return lines

    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None = None,
    ) -> list:
        """No configurable hazards for stand actuation (same as FlipMirror)."""
        return []

    @staticmethod
    def _sleepPumpingEvents(seconds: float) -> None:
        """Block briefly while keeping the Qt event loop responsive."""
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            QtCore.QCoreApplication.processEvents(
                QtCore.QEventLoop.AllEvents,
                int(min(remaining, 0.05) * 1000),
            )
            time.sleep(min(remaining, 0.01))

    def toggleMode(self):
        if self._manager is None or not self._manager.isConnected():
            self._widget.setConnected(False)
            return

        if self._current_mode == "FLUO":
            self.setCSMode()
        else:
            self.setFluoMode()

    def _connect_widget_signals(self):
        self._widget.sigModeChanged.connect(self.setMode)
        self._widget.sigCubeChanged.connect(self.setCubeByName)
        self._widget.sigPortSideChanged.connect(self._onPortSideChanged)

    def _init_widget(self):
        fluo_cubes = [
            name
            for slot, name in sorted(self._cube_slot_to_name.items())
            if name != "EMP_BF"
        ]

        self._widget.setCubeChoices(fluo_cubes)

        if fluo_cubes:
            self._last_selected_fluo_cube_name = fluo_cubes[0]
            self._widget.setCurrentCube(self._last_selected_fluo_cube_name)

        self._widget.setCurrentPortSide("Left")
        self._current_port_side = "Left"
        self._widget.setMode(self._current_mode)
        self._widget.setConnected(self._manager.isConnected())

    def _safe_call(self, func, *args, raiseOnError=False):
        try:
            result = func(*args)
            self._widget.setConnected(self._manager.isConnected())
            return result
        except Exception:
            self._widget.setConnected(self._manager.isConnected())
            if raiseOnError:
                raise
            return None

    def setMode(self, mode):
        if mode == "FLUO":
            self.setFluoMode()
        elif mode == "CS":
            self.setCSMode()

    def _get_selected_fluo_cube_name(self):
        if self._last_selected_fluo_cube_name in self._cube_name_to_slot:
            return self._last_selected_fluo_cube_name

        for slot, name in sorted(self._cube_slot_to_name.items()):
            if name != "EMP_BF":
                return name

        return None

    def configureSettling(self):
        """Change the settling policy immediately; persist outside Setup Modes."""
        selected = self._widget.editSettlingPreferences(self._settlingPolicy())
        if selected is None:
            return
        try:
            save_preferences(self._setup_name, selected)
        except (OSError, ValueError) as error:
            self._setSettlingStatus(f'Cannot save Leica settling settings: {error}', error=True)
            return
        self._settling = selected
        self._setSettlingStatus(f'Leica settling delay: {selected.delay_ms} ms (next movement)')

    def _settlingPolicy(self):
        return getattr(self, '_settling', LeicaSettlingPreferences())

    def _setSettlingStatus(self, message='', *, error=False):
        setter = getattr(self._widget, 'setSettlingStatus', None)
        if callable(setter):
            setter(message, error=error)
        if error:
            self.__logger.warning(message)

    def _cancelPendingSettling(self):
        self._settle_token = getattr(self, '_settle_token', 0) + 1
        return self._settle_token

    def _finishSettling(self, token, restore_shutter):
        if token != self._settle_token:
            return
        if self._manager is None or not self._manager.isConnected():
            raise RuntimeError('Leica disconnected during settling')
        if restore_shutter:
            self._finishSetFluoMode(raiseOnError=True)
        self._setSettlingStatus('')

    def _settleMovement(self, *, blocking=False, restore_shutter=False):
        token = self._cancelPendingSettling()
        policy = self._settlingPolicy()
        if blocking:
            self._sleepPumpingEvents(policy.delay_ms / 1000.0)
            if token != self._settle_token:
                raise RuntimeError('Leica settling was superseded by another command')
            self._finishSettling(token, restore_shutter)
        else:
            def finish():
                if token != self._settle_token:
                    return
                try:
                    self._finishSettling(token, restore_shutter)
                except Exception as error:
                    self._setSettlingStatus(f'Leica illumination restore failed: {error}', error=True)
            QtCore.QTimer.singleShot(policy.delay_ms, finish)

    def _shutterWasOn(self):
        """Preserve an intentionally closed shutter when the driver can tell us.

        With older drivers lacking shutter readback, the best available hint is
        the controller's last commanded intent. External shutter control cannot
        be identified until the driver exposes its readback.
        """
        getter = getattr(self._manager, 'getILshutter', None)
        if callable(getter):
            try:
                observed = getter()
                if observed in (0, 1, False, True):
                    return bool(observed)
                if isinstance(observed, str) and observed.strip() in ('0', '1'):
                    return observed.strip() == '1'
            except Exception as error:
                self.__logger.warning(f'Leica shutter readback unavailable: {error}')
        return getattr(self, '_illumination_intended_on', True)

    def _performFluoModeTransition(self, *, raiseOnError=False,
                                   waitForShutter=False, portSide=None):
        """Establish FLUO path and reopen illumination only after settling."""
        if self._manager is None or not self._manager.isConnected():
            self._widget.setConnected(False)
            if raiseOnError:
                raise RuntimeError('Leica stand is not connected')
            return
        self._cancelPendingSettling()
        try:
            # Keep the existing, hardware-tested FLUO transition commands.
            self._safe_call(self._manager.setCS, raiseOnError=True)
            name = self._get_selected_fluo_cube_name()
            slot = self._cube_name_to_slot.get(name) if name else None
            if slot is not None:
                self._safe_call(self._manager.setCube, slot, raiseOnError=True)
            self._safe_call(self._manager.setILFieldDiaphragm, 12, raiseOnError=True)
            self._safe_call(self._manager.setCameraPort, raiseOnError=True)
            if portSide is not None:
                self.setPortSideByName(portSide, raiseOnError=True)
            self._settleMovement( blocking=waitForShutter, restore_shutter=True)
        except Exception as error:
            self._setSettlingStatus(f'Leica FLUO transition failed: {error}', error=True)
            if raiseOnError:
                raise
            return
        self._current_mode = 'FLUO'
        self._illumination_intended_on = True
        self._widget.setMode('FLUO')

    def setFluoMode(self):
        return self._performFluoModeTransition()

    def _finishSetFluoMode(self, *, raiseOnError=False):
        if self._manager is None or not self._manager.isConnected():
            self._widget.setConnected(False)
            if raiseOnError:
                raise RuntimeError('Leica disconnected before illumination restoration')
            return
        self._safe_call(self._manager.setILshutter, 1, raiseOnError=raiseOnError)

    def _performCSModeTransition(self, *, raiseOnError=False,
                                 waitForCompletion=False, portSide=None):
        if self._manager is None or not self._manager.isConnected():
            self._widget.setConnected(False)
            if raiseOnError:
                raise RuntimeError('Leica stand is not connected')
            return
        self._cancelPendingSettling()
        try:
            self._safe_call(self._manager.setCS, raiseOnError=True)
            slot = self._cube_name_to_slot.get('EMP_BF')
            if slot is not None:
                self._safe_call(self._manager.setCube, slot, raiseOnError=True)
            self._safe_call(self._manager.setCameraPort, raiseOnError=True)
            self._safe_call(self._manager.setMagnScan, raiseOnError=True)
            self._widget.setCurrentPortSide('Left')
            self._current_port_side = 'Left'
            if portSide is not None:
                self.setPortSideByName(portSide, raiseOnError=True)
            self._settleMovement( blocking=waitForCompletion, restore_shutter=False)
        except Exception as error:
            self._setSettlingStatus(f'Leica CS transition failed: {error}', error=True)
            if raiseOnError:
                raise
            return
        self._current_mode = 'CS'
        self._illumination_intended_on = False
        self._widget.setMode('CS')

    def setCSMode(self):
        return self._performCSModeTransition()

    def _applyFluoConfiguration(self, cube_name, port, *, wait=False, setPort=True):
        if self._current_mode != 'FLUO':
            raise RuntimeError('Fluorescence configuration requires FLUO mode')
        slot = self._cube_name_to_slot[cube_name]
        shutter_was_on = self._shutterWasOn()
        self._cancelPendingSettling()
        self._safe_call(self._manager.setCube, slot, raiseOnError=True)
        if setPort:
            self.setPortSideByName(port, raiseOnError=True)
        self._last_selected_fluo_cube_name = cube_name
        self._widget.setCurrentCube(cube_name)
        self._settleMovement( blocking=wait, restore_shutter=shutter_was_on)

    @APIExport(runOnUIThread=True)
    def getLeicaCubeNames(self) -> list[str]:
        """List configured fluorescence cube names in slot order, excluding EMP_BF.
        Returns an empty list if no stand manager was initialized."""
        return [name for _, name in sorted(getattr(self, '_cube_slot_to_name', {}).items())
                if name != 'EMP_BF']

    @APIExport(runOnUIThread=True)
    def getLeicaCube(self) -> str | None:
        """Return the remembered fluorescence cube selection, or None if unknown.
        This is not hardware readback; in CS mode it is the selection for FLUO."""
        name = self._last_selected_fluo_cube_name
        return name if name in self.getLeicaCubeNames() else None

    @APIExport(runOnUIThread=True)
    def setLeicaCube(self, cubeName: str) -> None:
        """Switch only the fluorescence cube, preserving the port and mode.
        Requires a connected stand in FLUO mode. Waits for the configured
        settling delay and existing shutter restoration before returning.
        Raises on invalid names, disconnected hardware or transition failure.
        Laser settings are unchanged; manage excitation separately."""
        if self._manager is None or not self._manager.isConnected():
            raise RuntimeError('Leica stand is not connected')
        if cubeName not in self.getLeicaCubeNames():
            raise ValueError(f'Unknown fluorescence cube {cubeName!r}')
        try:
            self._applyFluoConfiguration(cubeName, self._current_port_side,
                                         wait=True, setPort=False)
        except Exception as error:
            self._setSettlingStatus(f'Leica cube change failed: {error}', error=True)
            raise

    def setCubeByName(self, cube_name):
        if cube_name not in self._cube_name_to_slot or cube_name == 'EMP_BF':
            return
        if self._manager is None or not self._manager.isConnected():
            self._last_selected_fluo_cube_name = cube_name
            return
        if self._current_mode != 'FLUO':
            self._last_selected_fluo_cube_name = cube_name
            return
        try:
            self._applyFluoConfiguration(cube_name, self._current_port_side, wait=False, setPort=False)
        except Exception as error:
            self._setSettlingStatus(f'Leica cube change failed: {error}', error=True)

    def _onPortSideChanged(self, value):
        if self._manager is None or not self._manager.isConnected():
            return
        try:
            should_restore = self._current_mode == 'FLUO' and self._shutterWasOn()
            self._cancelPendingSettling()
            self.setPortSideByName(value, raiseOnError=True)
            slot = self._cube_name_to_slot.get(self._get_selected_fluo_cube_name())
            if self._current_mode == 'CS':
                slot = self._cube_name_to_slot.get('EMP_BF')
            self._settleMovement( blocking=False, restore_shutter=should_restore)
        except Exception as error:
            self._setSettlingStatus(f'Leica port change failed: {error}', error=True)

    def setPortSideByName(self, value, *, raiseOnError=False):
        if self._manager is None or not self._manager.isConnected():
            self._widget.setConnected(False)
            if raiseOnError:
                raise RuntimeError('Leica stand is not connected')
            return
        if value == 'Left':
            self._safe_call(self._manager.setMagnScan, raiseOnError=raiseOnError)
        elif value == 'Right':
            self._safe_call(self._manager.setMagn1, raiseOnError=raiseOnError)
        else:
            if raiseOnError:
                raise ValueError(f'Invalid Leica port: {value!r}')
            return
        self._current_port_side = value
        self._widget.setCurrentPortSide(value)
