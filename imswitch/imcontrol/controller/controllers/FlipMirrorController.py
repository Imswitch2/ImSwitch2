from imswitch.imcommon.model import APIExport, initLogger
from imswitch.imcontrol.model import getWidgetStatePersistence

from ..setup_mode_apply_refusal import ComponentStateRefusal
from ..basecontrollers import (
    ComponentStateApplyMode,
    ImConWidgetController,
    SetupModeApplyPriority,
    SetupModeStateItemSpec,
    StatefulComponentMixin,
)


class FlipMirrorController(StatefulComponentMixin, ImConWidgetController):
    """Controller for FlipMirrorWidget."""

    # StatefulComponentMixin attributes
    componentName = 'FlipMirror'
    stateSchemaVersion = 1
    legacyStateNames = ()
    setupModeCategory = 'beam_path'
    setupModeApplyPriority = SetupModeApplyPriority.BEAM_PATH
    setupModeHardwareCritical = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.__logger = initLogger(self, tryInheritParent=True)

        self._manager = getattr(self._master, "flipMirrorsManager", None)
        self._names = []

        # follower -> master
        self._master_by_follower = {}

        # master -> set(followers)
        self._followers_by_master = {}

        if self._manager is None or not self._manager.hasDevices():
            self._widget.setAllEnabled(False)
            return

        self._names = self._manager.getAllDeviceNames()

        for name in self._names:
            manager = self._manager[name]

            if hasattr(manager, "get_state_names"):
                state_names = manager.get_state_names()
            else:
                state_names = {0: "0", 1: "1"}

            self._widget.addFlipMirror(name, state_names=state_names)

        self._widget.sigStateChanged.connect(self.move_flip)
        self._widget.sigLinkChanged.connect(self.set_link)

        # Lifecycle callbacks run on the Hardware Status reconnect worker.
        # Reconnect only restores connectivity and observes the actual mirror
        # state; it never replays link/follower motion.
        self._deviceLifecycleListener = None
        lifecycleService = getattr(self._master, 'deviceLifecycleService', None)
        if lifecycleService is not None:
            self._deviceLifecycleListener = self._deviceLifecycleChanged
            lifecycleService.addListener(self._deviceLifecycleListener)

        self._refresh_all_states()
        self._refresh_link_ui()
        
        # Register with unified state persistence
        getWidgetStatePersistence().register('FlipMirror', self)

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
            if getattr(device_id, 'kind', None) == 'flip_mirror'
        )
        if not affected:
            return
        self._invokeOnControllerThreadIfNeeded(
            lambda: self._refreshLifecycleAffectedFlipMirrors(affected)
        )

    def _refreshLifecycleAffectedFlipMirrors(self, device_ids):
        known = set(self._names)
        for device_id in device_ids:
            if device_id.name not in known:
                continue
            manager = self._manager[device_id.name]
            cached_state = getattr(manager, 'get_cached_state', lambda: None)()
            if cached_state is not None and self._is_connected(device_id.name):
                self._widget.setState(device_id.name, cached_state)
        self._refresh_link_ui()

    def getComponentState(self) -> dict:
        """Snapshot the current flip mirror states and link configuration."""
        mirrors = {}

        for name in self._names:
            state = None
            connected = self._is_connected(name)
            if connected:
                try:
                    state = int(self._manager[name].get_state())
                except Exception as e:
                    self.__logger.error(f"Failed to snapshot flip mirror {name}: {e}")

            mirrors[name] = {
                "state": state,
                "connected": connected,
            }

        return {
            "mirrors": mirrors,
            "links": dict(self._master_by_follower),
        }

    def _setupModePositionNames(self, name):
        try:
            manager = self._manager[name]
            names = manager.get_state_names() if hasattr(manager, 'get_state_names') else {}
            return {pos: str(names.get(pos, names.get(str(pos), f'Position {pos}')))
                    for pos in (0, 1)}
        except Exception:
            return {0: 'Position 0', 1: 'Position 1'}

    def getSetupModeStateItems(self):
        """Expose individual mirror states and follower links for granular modes."""
        items = []
        for name in self._names:
            names = self._setupModePositionNames(name)
            items.append(SetupModeStateItemSpec(
                id=f"mirror/{name}/state",
                label=name,
                section="Mirror positions",
                description=f'Position of flip mirror "{name}".',
                editor={
                    "kind": "enum",
                    "choices": [
                        {"label": names[0], "value": 0},
                        {"label": names[1], "value": 1},
                    ],
                },
            ))
        for follower in self._names:
            items.append(SetupModeStateItemSpec(
                id=f"link/{follower}",
                label=f"{follower} follows",
                section="Mirror links",
                description=f'Optional master link for flip mirror "{follower}".',
                editor={
                    "kind": "enum",
                    "choices": ([{"label": "None", "value": None}] + [
                        {"label": master, "value": master}
                        for master in self._names if master != follower
                    ]),
                },
            ))
        return items

    def selectSetupModeStateItems(
        self, state: dict, *, selectedItems: list[str], previousState: dict | None = None
    ) -> dict:
        """Project flip-mirror state without losing explicit unlinked values."""
        mirrors = (state or {}).get("mirrors") or {}
        links = (state or {}).get("links") or {}
        projected = {"mirrors": {}, "links": {}}
        for item_id in selectedItems:
            if item_id.startswith("mirror/") and item_id.endswith("/state"):
                name = item_id[len("mirror/"):-len("/state")]
                if name in mirrors:
                    projected["mirrors"][name] = dict(mirrors[name]) if isinstance(mirrors[name], dict) else mirrors[name]
            elif item_id.startswith("link/"):
                follower = item_id[len("link/"):]
                if follower in self._names:
                    # ``None`` is meaningful: the selected follower should be unlinked.
                    projected["links"][follower] = links.get(follower)
        return projected

    def getSetupModeStateItemValues(self, state: dict) -> dict[str, object]:
        mirrors = (state or {}).get("mirrors") or {}
        links = (state or {}).get("links") or {}
        values = {}
        for name, mirror_state in mirrors.items():
            saved = mirror_state.get("state") if isinstance(mirror_state, dict) else mirror_state
            values[f"mirror/{name}/state"] = saved
        for follower in self._names:
            # ``None`` is a meaningful, directly editable value.
            values[f"link/{follower}"] = links.get(follower)
        return values

    def patchSetupModeStateItemValues(self, state: dict, values: dict[str, object]) -> dict:
        patched = dict(state or {})
        patched["mirrors"] = {
            name: (dict(value) if isinstance(value, dict) else value)
            for name, value in ((state or {}).get("mirrors") or {}).items()
        }
        patched["links"] = dict((state or {}).get("links") or {})
        for item_id, value in values.items():
            if item_id.startswith("mirror/") and item_id.endswith("/state"):
                name = item_id[len("mirror/"):-len("/state")]
                if name not in self._names:
                    raise ValueError(f'Unknown flip mirror "{name}"')
                value = int(value)
                if value not in (0, 1):
                    raise ValueError("Flip mirror position must be 0 or 1")
                current = patched["mirrors"].get(name)
                if isinstance(current, dict):
                    current = dict(current)
                    current["state"] = value
                    patched["mirrors"][name] = current
                else:
                    patched["mirrors"][name] = {"state": value}
            elif item_id.startswith("link/"):
                follower = item_id[len("link/"):]
                if follower not in self._names:
                    raise ValueError(f'Unknown flip mirror "{follower}"')
                if value in ("", None):
                    patched["links"].pop(follower, None)
                else:
                    if value not in self._names or value == follower:
                        raise ValueError(f'Invalid master flip mirror "{value}"')
                    patched["links"][follower] = value
            else:
                raise ValueError(f'Unknown flip-mirror setup item "{item_id}"')
        return patched

    def applySetupModeState(
        self, state: dict, *, applyMode: ComponentStateApplyMode, selectedItems=None
    ) -> list[str]:
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        if applyMode != ComponentStateApplyMode.SETUP_MODE_APPLY:
            # Reuse the passive startup semantics on the projected payload.
            projected = self.selectSetupModeStateItems(state, selectedItems=list(selectedItems))
            return self.applyComponentState(projected, applyMode=applyMode)

        warnings = []
        mirrors = (state or {}).get("mirrors") or {}
        links = (state or {}).get("links") or {}

        # Apply selected physical positions first, without clearing unrelated links.
        for item_id in selectedItems:
            if not (item_id.startswith("mirror/") and item_id.endswith("/state")):
                continue
            name = item_id[len("mirror/"):-len("/state")]
            if name not in self._names:
                warnings.append(ComponentStateRefusal(f'Flip mirror "{name}" is not available.',
                                                   device=name, operation='position', code='device_unavailable'))
                continue
            if not self._is_connected(name):
                warnings.append(ComponentStateRefusal(f'Flip mirror "{name}" is not connected.',
                                                   device=name, operation='position', code='device_unavailable'))
                continue
            mirror_state = mirrors.get(name)
            saved_state = mirror_state.get("state") if isinstance(mirror_state, dict) else mirror_state
            if saved_state is None:
                warnings.append(ComponentStateRefusal(f'Flip mirror "{name}" has no saved state.',
                                                   device=name, operation='position'))
                continue
            if not self._safe_move_one(name, int(saved_state)):
                warnings.append(ComponentStateRefusal(f'Failed to move flip mirror "{name}" to state {saved_state}.',
                                                   device=name, operation='position'))

        # A selected link owns exactly that follower. Unselected links remain untouched.
        for item_id in selectedItems:
            if not item_id.startswith("link/"):
                continue
            follower = item_id[len("link/"):]
            if follower not in self._names:
                warnings.append(ComponentStateRefusal(f'Flip mirror follower "{follower}" is not available.',
                                                   device=follower, operation='link', code='device_unavailable'))
                continue
            master = links.get(follower)
            if master is not None and master not in self._names:
                warnings.append(ComponentStateRefusal(f'Flip mirror master "{master}" is not available.',
                                                   device=master, operation='link', code='device_unavailable'))
                continue
            if not self._setLink(follower, master, requireSync=True):
                if master is None:
                    warnings.append(ComponentStateRefusal(f'Failed to clear flip mirror link for {follower}.',
                                                   device=follower, operation='link'))
                else:
                    warnings.append(ComponentStateRefusal(f'Failed to restore flip mirror link {follower} -> {master}.',
                                                   device=follower, operation='link'))

        self._refresh_link_ui()
        return warnings

    def mergeSetupModeState(
        self, oldState: dict | None, candidateState: dict, *, selectedParts=None
    ) -> dict:
        """Merge selected mirror/link items while preserving dormant payloads."""
        import copy
        merged = copy.deepcopy(oldState or {"mirrors": {}, "links": {}})
        merged.setdefault("mirrors", {})
        merged.setdefault("links", {})
        candidate_mirrors = (candidateState or {}).get("mirrors") or {}
        candidate_links = (candidateState or {}).get("links") or {}
        for item_id in selectedParts or []:
            if item_id.startswith("mirror/") and item_id.endswith("/state"):
                name = item_id[len("mirror/"):-len("/state")]
                if name in candidate_mirrors:
                    merged["mirrors"][name] = copy.deepcopy(candidate_mirrors[name])
            elif item_id.startswith("link/"):
                follower = item_id[len("link/"):]
                if follower in candidate_links:
                    master = candidate_links[follower]
                    if master is None:
                        merged["links"].pop(follower, None)
                    else:
                        merged["links"][follower] = master
        return merged

    def applyComponentState(self, state: dict, *, applyMode: ComponentStateApplyMode) -> list[str]:
        """Restore flip mirror state from a snapshot.
        
        STARTUP_RESTORE:
        - Do NOT physically move mirrors
        - Do NOT set links (which would trigger physical moves)
        - Only update widget display/bookkeeping
        - Warn if saved state differs from current physical state
        
        SETUP_MODE_APPLY:
        - Restore links and move mirrors to saved states (full restoration)
        
        Args:
            state: Dict returned by getComponentState()
            applyMode: ComponentStateApplyMode.STARTUP_RESTORE or SETUP_MODE_APPLY
        
        Returns:
            List of warning strings (empty if fully successful)
        """
        warnings = []

        if self._manager is None or not self._manager.hasDevices():
            message = "No flip mirror manager/devices are available."
            return [ComponentStateRefusal(message, code='device_unavailable')
                    if applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY else message]

        if not isinstance(state, dict):
            return ["Saved flip mirror state is not a dictionary."]

        mirrors = state.get("mirrors", {})
        links = state.get("links", {})

        if not isinstance(mirrors, dict):
            warnings.append("Saved flip mirror mirror-state section is not a dictionary.")
            mirrors = {}
        if not isinstance(links, dict):
            warnings.append("Saved flip mirror link section is not a dictionary.")
            links = {}

        if applyMode == ComponentStateApplyMode.STARTUP_RESTORE:
            # STARTUP_RESTORE: Do NOT move mirrors, do NOT set links
            # Only check if saved state differs and warn
            for name, mirrorState in mirrors.items():
                if name not in self._names:
                    continue
                
                if not self._is_connected(name):
                    continue
                
                if isinstance(mirrorState, dict):
                    savedState = mirrorState.get("state")
                else:
                    savedState = mirrorState
                
                if savedState is None:
                    continue
                
                # Check if current state differs from saved state
                try:
                    currentState = int(self._manager[name].get_state())
                    if currentState != int(savedState):
                        warnings.append(
                            f'Flip mirror "{name}" not moved at startup: '
                            f'current state={currentState}, saved state={savedState}.'
                        )
                except Exception as e:
                    self.__logger.debug(f"Could not check flip mirror {name} state: {e}")
            
            if links:
                # By design at start-up, not a failure: logged, not shown.
                from imswitch.imcommon.model.state_contracts import RestoreWarning
                warnings.append(RestoreWarning(
                    "Flip mirror links not restored in startup mode.", critical=False))
            
        elif applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY:
            # SETUP_MODE_APPLY: Full restoration (current behavior)
            # Remove existing links first so physical states can be restored without
            # follower propagation from the old link graph.
            for follower in list(self._master_by_follower.keys()):
                self.set_link(follower, None)

            for name, mirrorState in mirrors.items():
                if name not in self._names:
                    warnings.append(ComponentStateRefusal(f'Flip mirror "{name}" is not available.',
                                                   device=name, operation='position', code='device_unavailable'))
                    continue

                if not self._is_connected(name):
                    warnings.append(ComponentStateRefusal(f'Flip mirror "{name}" is not connected.',
                                                   device=name, operation='position', code='device_unavailable'))
                    continue

                if isinstance(mirrorState, dict):
                    savedState = mirrorState.get("state")
                else:
                    savedState = mirrorState

                if savedState is None:
                    warnings.append(ComponentStateRefusal(f'Flip mirror "{name}" has no saved state.',
                                                   device=name, operation='position'))
                    continue

                if not self._safe_move_one(name, int(savedState)):
                    warnings.append(ComponentStateRefusal(f'Failed to move flip mirror "{name}" to state {savedState}.',
                                                   device=name, operation='position'))

            for follower, master in links.items():
                if follower not in self._names:
                    warnings.append(ComponentStateRefusal(f'Flip mirror follower "{follower}" is not available.',
                                                   device=follower, operation='link', code='device_unavailable'))
                    continue
                if master not in self._names:
                    warnings.append(ComponentStateRefusal(f'Flip mirror master "{master}" is not available.',
                                                   device=master, operation='link', code='device_unavailable'))
                    continue
                if not self._setLink(follower, master, requireSync=True):
                    warnings.append(ComponentStateRefusal(f'Failed to restore flip mirror link {follower} -> {master}.',
                                                   device=follower, operation='link'))

        self._refresh_link_ui()
        return warnings

    def describeComponentState(self, state: dict) -> list[str]:
        """Generate human-readable summary of a saved flip mirror state.
        
        Args:
            state: Dict returned by getComponentState()
        
        Returns:
            List of formatted strings suitable for setup-mode inspector
        """
        state = state or {}
        summaries = []
        
        mirrors = state.get("mirrors", {})
        links = state.get("links", {})
        
        if mirrors:
            summaries.append("  mirrors:")
            for name, mirrorState in sorted(mirrors.items()):
                if isinstance(mirrorState, dict):
                    savedState = mirrorState.get("state")
                    connected = mirrorState.get("connected", False)
                else:
                    savedState = mirrorState
                    connected = True
                
                conn_str = "connected" if connected else "disconnected"
                positions = self._setupModePositionNames(name)
                try:
                    state_str = positions.get(int(savedState), str(savedState))
                except (TypeError, ValueError):
                    state_str = str(savedState) if savedState is not None else 'N/A'
                summaries.append(f"    {name}: state={state_str}, {conn_str}")
        
        if links:
            summaries.append("  links:")
            for follower, master in sorted(links.items()):
                summaries.append(f"    {follower} → {master}")
        
        return summaries or ["  no flip mirror state"]

    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None = None
    ) -> list[dict]:
        """Identify potential hazards in a saved flip mirror state.
        
        Flip mirrors are beam-path activation; they do not have configurable
        hazard thresholds. Returns empty list for both modes.
        
        Args:
            state: Dict returned by getComponentState()
            applyMode: The mode in which the state would be applied
            context: Optional consumer-provided context (unused for flip mirrors)
        
        Returns:
            Empty list (no hazards reported for flip mirrors)
        """
        return []

    def _is_connected(self, name):
        try:
            return bool(self._manager[name].is_connected())
        except Exception:
            return False

    def _get_error(self, name):
        try:
            return self._manager[name].get_last_error()
        except Exception:
            return None

    def _safe_get_state(self, name):
        try:
            state = self._manager[name].get_state()
            self._widget.setState(name, state)
            self._publishState(name, state)
            return state
        except Exception as e:
            self.__logger.error(f"Failed to read flip mirror {name}: {e}")
            return None

    def _publishState(self, name, state):
        """Record the mirror position with every recording
        (FlipMirror:<name>:State). Nothing listens for the key: writing it
        never moves a mirror, and replay shows it without applying it."""
        try:
            self._commChannel.sharedAttrs[('FlipMirror', name, 'State')] = (
                None if state is None else int(state))
        except Exception:  # noqa: BLE001 - metadata must not break a move
            pass

    def _safe_move_one(self, name, state):
        try:
            self._manager[name].move_to(state)
            self._widget.setState(name, state)
            self._publishState(name, state)
            return True
        except Exception as e:
            self.__logger.error(f"Failed to move flip mirror {name} to {state}: {e}")
            return False

    def _refresh_all_states(self):
        for name in self._names:
            if self._is_connected(name):
                self._safe_get_state(name)

        self._refresh_link_ui()

    def _refresh_link_ui(self):
        for name in self._names:
            current_master = self._master_by_follower.get(name)

            choices = self._valid_master_choices_for(name)
            self._widget.setMasterChoices(name, choices, current_master=current_master)
            self._widget.setLink(name, current_master)

        for name in self._names:
            connected = self._is_connected(name)
            is_follower = name in self._master_by_follower
            has_followers = len(self._followers_by_master.get(name, set())) > 0

            state_enabled = connected and not is_follower

            # A follower must keep link controls enabled so it can be unlinked.
            # A master with followers cannot itself be linked to something else.
            link_enabled = connected and not has_followers

            if not connected:
                error = self._get_error(name)
                status = "Error" if error else "Disconnected"
            else:
                status = "OK"

            self._widget.setRowState(
                name,
                connected=connected,
                state_enabled=state_enabled,
                link_enabled=link_enabled,
                status_text=status,
            )

    def _valid_master_choices_for(self, follower_name):
        choices = []

        for candidate in self._names:
            if candidate == follower_name:
                continue

            if not self._is_connected(candidate):
                continue

            # No chains: a follower cannot be used as a master.
            if candidate in self._master_by_follower:
                continue

            # A mirror that already follows something cannot itself become a follower.
            # If follower_name has followers, it should not be linkable.
            if len(self._followers_by_master.get(follower_name, set())) > 0:
                continue

            choices.append(candidate)

        return choices

    def _is_valid_link(self, follower_name, master_name):
        if follower_name not in self._names:
            return False

        if master_name not in self._names:
            return False

        if follower_name == master_name:
            return False

        if not self._is_connected(follower_name) or not self._is_connected(master_name):
            return False

        # No chains: master cannot already be a follower.
        if master_name in self._master_by_follower:
            return False

        # No chains/cycles: follower cannot already be a master.
        if len(self._followers_by_master.get(follower_name, set())) > 0:
            return False

        return True

    @APIExport(runOnUIThread=True)
    def move_flip(self, name, state):
        """Move one flip mirror and all linked followers to state 0 or 1.

        Returns True when every mirror moved, False otherwise (a follower, an
        unknown name, a device error): the smart pipeline's flip-mirror action
        reads it."""
        state = int(state)

        if name in self._master_by_follower:
            self.__logger.warning(f"Ignoring manual move for follower flip mirror {name}")
            self._refresh_link_ui()
            return False

        if name not in self._names:
            self.__logger.error(f"Unknown flip mirror: {name}")
            return False

        ok = self._safe_move_one(name, state)

        for follower in sorted(self._followers_by_master.get(name, set())):
            follower_ok = self._safe_move_one(follower, state)
            ok = ok and follower_ok

        self._refresh_link_ui()
        return ok

    @APIExport(runOnUIThread=True)
    def set_link(self, follower_name, master_name):
        """Set or remove follower -> master link."""
        return self._setLink(follower_name, master_name)

    def _setLink(self, follower_name, master_name, *, requireSync=False):
        if follower_name not in self._names:
            self.__logger.error(f"Unknown follower flip mirror: {follower_name}")
            return False

        # Unlink
        if master_name is None:
            old_master = self._master_by_follower.pop(follower_name, None)
            if old_master is not None:
                self._followers_by_master.get(old_master, set()).discard(follower_name)
                if len(self._followers_by_master.get(old_master, set())) == 0:
                    self._followers_by_master.pop(old_master, None)

            self._refresh_link_ui()
            return True

        # Link
        if not self._is_valid_link(follower_name, master_name):
            self.__logger.error(
                f"Invalid flip mirror link: {follower_name} -> {master_name}"
            )
            self._refresh_link_ui()
            return False

        # Remove previous link if any.
        old_master = self._master_by_follower.pop(follower_name, None)
        if old_master is not None:
            self._followers_by_master.get(old_master, set()).discard(follower_name)

        self._master_by_follower[follower_name] = master_name
        self._followers_by_master.setdefault(master_name, set()).add(follower_name)

        # Immediate sync: follower physically takes master's current state.
        master_state = self._safe_get_state(master_name)
        synced = master_state is not None and self._safe_move_one(follower_name, master_state)

        self._refresh_link_ui()
        return bool(synced) if requireSync else True

    @APIExport(runOnUIThread=True)
    def get_flip_state(self, name):
        """Return current state of one flip mirror."""
        if name not in self._names:
            raise ValueError(f"Unknown flip mirror: {name}")

        return self._manager[name].get_state()
