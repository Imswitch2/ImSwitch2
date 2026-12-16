from __future__ import annotations

import copy
from dataclasses import asdict
import math
import os
import time
import traceback
from pathlib import Path
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from slmcore import SLMDefinition, SLMStartupPreferences
    from slmcore.host import SLMDeviceProvider, SLMHostServices
    from slmcore.qt import SLMQtSession

from ..setup_mode_bindings import (
    BindingItem, BindingSpec, ReferenceUnavailable, captureBinding,
    normalizeBinding, resolveBinding, editBinding, comparisonValues,
)
from ..basecontrollers import (
    ComponentStateApplyMode,
    ImConWidgetController,
    SetupModeApplyPriority,
    SetupModeStateItemSpec,
    StatefulComponentMixin,
)
from imswitch.imcommon.model import APIExport, dirtools,initLogger, signaltools
from imswitch.imcontrol.model import configfiletools,getWidgetStatePersistence
from imswitch.imcontrol.model.panels import PanelDependencyError
from imswitch.imcontrol.model.devices.acquisition_gate import get_acquisition_gate


OBSERVATION_ITEM = "slm/observation_plane"

# Keys under which each SLM is saved with every recording (shared attributes):
# SLM:<setup key>:<attr>.
_attrCategory = "SLM"
_controlModeAttr = "ControlMode"
_configNameAttr = "ConfigName"
_configPathAttr = "ConfigPath"
_focalLengthsAttr = "FocalLengths"
_observationPlaneAttr = "ObservationPlane"
_patternsAttr = "Patterns"
# A drag in the panel changes the frame many times a second: the record is
# brought up to date on the next turn of the event loop after a change, and
# then at most once per this interval while changes keep coming.
_RECORDING_STATE_DELAY_MS = 250


def section_pattern_record(state: Mapping) -> dict:
    """What one SLM section displays, from ``SLMSectionState.to_dict()``.

    Only what takes part: the phase patterns that are switched on, each with
    its parameters, the selected hologram target, the aberration terms while
    their group is on, and the correction switches. ``active`` is the
    switch of the whole group, kept beside the items because a pattern that is
    on inside a group that is off is not displayed.
    """
    if not isinstance(state, Mapping):
        raise TypeError("SLM section state is not a mapping")
    record = {}
    patterns = state.get("patterns")
    if isinstance(patterns, Mapping):
        items = {}
        for name, item in (patterns.get("items") or {}).items():
            params = dict((item or {}).get("params") or {})
            if params.pop("active", False):
                items[str(name)] = params
        record["patterns"] = {"active": bool(patterns.get("active")), "items": items}
    cgh = state.get("cgh")
    if isinstance(cgh, Mapping):
        target = cgh.get("selected_target")
        entry = {"active": bool(cgh.get("active")),
                 "target": None if target is None else str(target)}
        if target is not None:
            entry["params"] = dict(
                ((cgh.get("items") or {}).get(target) or {}).get("params") or {})
        record["cgh"] = entry
    aberrations = state.get("aberrations")
    if isinstance(aberrations, Mapping):
        # Aberration items have no switch of their own: the group's counts.
        record["aberrations"] = {
            "active": bool(aberrations.get("active")),
            "items": {str(name): dict((item or {}).get("params") or {})
                      for name, item in (aberrations.get("items") or {}).items()}
            if aberrations.get("active") else {},
        }
    corrections = state.get("corrections")
    if isinstance(corrections, Mapping):
        record["corrections"] = {str(name): value for name, value in corrections.items()
                                 if isinstance(value, (bool, int, float, str))}
    return record


class SLMsController(StatefulComponentMixin,ImConWidgetController):
    """Thin ImSwitch adapter around reusable slmcore SLM application control."""

    componentName = "SLMs"
    setupModeDisplayName = "SLM"
    stateSchemaVersion = 1
    legacyStateNames = ()
    setupModeCategory = "spatial_light_modulator"
    setupModeApplyPriority = SetupModeApplyPriority.MULTI_SPATIAL_LIGHT_MODULATOR
    setupModeHardwareCritical = True

    def __init__(self,*args: Any,**kwargs: Any) -> None:
        # Class discovery (including scripting docs) must not load optional hardware.
        try:
            from slmcore import SLMWorkspace
            from slmcore.host import create_image_measurement
            from slmcore.qt import (
                DEFAULT_RUNTIME_VIEW_INTERACTION_SETTINGS,
                SLMQtSessionFactory, SLMQtSessionGroup, SLMWorkspaceCoordinator,
            )
            from .slm_host_bridge import SLMHostBridge
            from .slm_pattern_names import install_named_pattern_views
        except ImportError as error:
            raise PanelDependencyError(
                'SLMCore could not be loaded. Install the supported version:\n'
                'python -m pip install "slmcore-microscopy[qt]==0.2.0"\n'
                f'{error}'
            ) from error
        super().__init__(*args,**kwargs)
        self.__logger = initLogger(self)
        self._slm_display_names: dict[str,str] = {}
        self._slm_infos: dict[str,Any] = {}
        self._slm_qt_sessions: dict[str,SLMQtSession] = {}
        self._slm_device_subscriptions = {}
        self._interaction_settings = DEFAULT_RUNTIME_VIEW_INTERACTION_SETTINGS

        install_named_pattern_views()
        self._measurement_factory = create_image_measurement
        self._initialize_storage(SLMWorkspace)
        self._slm_qt_factory = SLMQtSessionFactory(
            workspace=self._workspace,
        )
        self._slm_qt_group = SLMQtSessionGroup(
            observation_plane_service=self._slm_qt_factory.observation_plane_service,
        )
        # One public subscription point for Setup Modes and future alignment tools.
        self.slm_host_bridge = SLMHostBridge(self._slm_qt_group, parent=self._widget)
        self._followSlmStateForRecording()
        self._slm_workspace_coordinator = SLMWorkspaceCoordinator(
            self._slm_qt_group,
            self._workspace,
            parent_widget=self._widget,
            parent=self._widget,
        )
        self._slm_qt_group.sigControlModeChanged.connect(
            self._widget.set_control_mode,
        )
        self._slm_qt_group.sigControlModeAvailabilityChanged.connect(
            self._widget.set_control_mode_change_enabled,
        )
        self._widget.sigControlModeRequested.connect(
            self.on_control_mode_requested,
        )
        self._widget.sigWorkspaceRequested.connect(
            self.on_workspace_requested,
        )
        try:
            self._initialize_slms()
        except ImportError as error:
            self._dispose_slm_sessions()
            raise PanelDependencyError(
                'SLMCore could not be loaded. Install the supported version:\n'
                'python -m pip install "slmcore-microscopy[qt]==0.2.0"\n'
                f'{error}'
            ) from error
        if self._slm_display_names:
            getWidgetStatePersistence().register("SLMs",self)
        self._publishRecordingState()

    # ------------------------------------------------------------------
    # Scripting API
    # ------------------------------------------------------------------

    @APIExport(runOnUIThread=True)
    def getSLMNames(self) -> list[str]:
        """Return the setup device keys of the initialized SLM sessions.

        The keys (not the display labels) identify SLMs in the other API calls.
        An initialized session may be disconnected or use mock hardware.
        """
        return list(self._slm_qt_sessions)

    @APIExport(runOnUIThread=True)
    def getSLMConfigNames(self, slmName: str) -> list[str]:
        """List saved configuration filenames for the given SLM.

        The names include the file extension and refer to that SLM's workspace
        configuration directory. Listing does not validate Fast Config eligibility.
        """
        return [metadata.name for metadata in self._slm_qt_session(slmName).list_configs()]

    @APIExport(runOnUIThread=True)
    def getSLMCurrentConfig(self, slmName: str) -> str | None:
        """Return the active configuration path, or None if no config is active.

        In Fast Config this is the compiled configuration path. In Editor it
        is the loaded configuration path, even if the live state has unsaved edits.
        A path is not a guarantee of physical hardware upload.
        """
        from slmcore.qt import SLMControlMode

        session = self._slm_qt_session(slmName)
        path = (session.fast_config_path if session.control_mode is SLMControlMode.FAST_CONFIG
                else session.current_config_path)
        return str(path) if path is not None else None

    @APIExport(runOnUIThread=True)
    def loadSLMConfig(self, slmName: str, config: str) -> str:
        """Load a saved SLM configuration by filename (with extension) or absolute path.

        Relative paths resolve against that SLM's configuration directory.
        In Editor, loading respects unsaved-change prompts and rejects
        incompatible calibrations or corrections. In Fast Config, it activates
        the validated compiled frame without reconstructing the editable state.
        Returns the active path on success; raises on missing files, refusal,
        incomplete loading or a recorded upload error. Disconnected and mock
        sessions may load successfully without a physical upload.
        """
        session = self._slm_qt_session(slmName)
        path = Path(session.resolve_config_path(config)).resolve()
        if not path.is_file():
            raise FileNotFoundError(f'SLM {slmName}: configuration not found: {path}')
        loaded = self._load_slm_configuration(slmName, str(path))
        if session.last_upload_error is not None:
            raise RuntimeError(
                f'SLM {slmName}: configuration loaded but frame upload failed'
            ) from session.last_upload_error
        return loaded

    @APIExport(runOnUIThread=True)
    def getSLMControlMode(self) -> str:
        """Return the shared SLM control mode: ``editor`` or ``fast_config``."""
        return self.slm_host_bridge.control_mode.value

    @APIExport(runOnUIThread=True)
    def setSLMControlMode(self, mode: str) -> None:
        """Switch all initialized SLM sessions to ``editor`` or ``fast_config``.

        Uses the normal shared mode transition, including its confirmation
        dialogs and compiled-frame validation. Raises if the change is refused
        or cannot be completed. Does not connect disconnected hardware.
        """
        self.slm_host_bridge.set_control_mode(mode)

    # ------------------------------------------------------------------
    # ImSwitch unified component state
    # ------------------------------------------------------------------

    # Capture hardware state, not the preset source of a focal binding. Preset
    # intent lives in focalLengths entries (specific value or config reference).
    def getComponentState(self) -> dict:
        from slmcore.qt import SLMControlMode

        bridge = self.slm_host_bridge
        slms = {}
        for slm_key, slm_name in self._slm_display_names.items():
            session = self._slm_qt_session(slm_key)
            mode = session.control_mode
            path = (session.fast_config_path if mode is SLMControlMode.FAST_CONFIG
                    else session.current_config_path)
            entry = {"slmName": slm_name}
            if path:
                entry.update(configPath=path, configName=os.path.basename(path),
                             config={"path": path})
            focals = {}
            # Fast Config uses the compiled frame as-is: no focal overrides.
            if mode is SLMControlMode.EDITOR:
                for address in bridge.section_addresses():
                    if address.slm_key != slm_key:
                        continue
                    try:
                        if bridge.focal_is_available(address, writable=True):
                            focals[address.section_key] = bridge.get_focal_length(address)
                    except Exception:
                        # Missing readback must remain unverifiable, not fabricated.
                        self.__logger.debug("SLM focal readback unavailable", exc_info=True)
            if focals:
                entry['focalLengths'] = focals
            slms[slm_key] = entry
        state = {'controlMode': bridge.control_mode.value, 'slms': slms}
        try:
            if bridge.measurement_planes():
                state['observationPlane'] = bridge.get_measurement_plane()
        except Exception:
            self.__logger.debug("SLM measurement plane unavailable", exc_info=True)
        return state

    # ------------------------------------------------------------------
    # State saved with recordings
    # ------------------------------------------------------------------

    def _debugRecording(self, message: str) -> None:
        try:
            self.__logger.debug(message, exc_info=True)
        except Exception:  # a controller built without its constructor (tests)
            pass

    def _followSlmStateForRecording(self) -> None:
        """Keep the published SLM state current with the bridge's changes.

        The state is published only while its changes can be followed: a
        record that cannot be kept current would go stale without a sign, so
        when the bridge's change signal cannot be connected nothing is
        published at all (recordings then hold no ``SLM:*`` keys) and one
        warning says so.
        """
        self._recordingStateFollowed = False
        self._recordingStateTimer = None
        try:
            self.slm_host_bridge.sigStateChanged.connect(
                self._onSlmStateChangedForRecording)
        except Exception:  # noqa: BLE001 - metadata must not break the panel
            try:
                self.__logger.warning(
                    "The SLM panel's changes cannot be followed, so the SLM "
                    "state is not saved with recordings (no SLM:* metadata).",
                    exc_info=True)
            except Exception:  # a controller built without its constructor
                pass
            return
        self._recordingStateFollowed = True
        try:
            from qtpy import QtCore
            timer = QtCore.QTimer(self._widget)
            timer.setSingleShot(True)
            timer.timeout.connect(self._publishRecordingState)
            self._recordingStateTimer = timer
        except Exception:  # noqa: BLE001 - without a timer every change publishes
            self._debugRecording("SLM state is published on every change")

    def _onSlmStateChangedForRecording(self, event) -> None:
        """Schedule the record after a change of the SLM state.

        A change is published on the next turn of the event loop, so a
        recording started after it (recordings start from the same loop)
        copies the current state. While changes keep coming (a drag), the
        record is updated at most every ``_RECORDING_STATE_DELAY_MS``: a
        recording started in the middle of such a burst can hold a state up
        to that much older than the frame on the SLM.
        """
        if getattr(event, "kind", None) in ("upload_failed", "parameter_error"):
            return
        timer = self.__dict__.get("_recordingStateTimer")
        if timer is None:
            self._publishRecordingState()
        elif not timer.isActive():
            last = self.__dict__.get("_recordingStatePublishedAt")
            elapsedMs = (_RECORDING_STATE_DELAY_MS if last is None
                         else (time.monotonic() - last) * 1000.0)
            timer.start(int(min(_RECORDING_STATE_DELAY_MS,
                                max(0.0, _RECORDING_STATE_DELAY_MS - elapsedMs))))

    def _recordedPatterns(self, slm_key: str):
        """Displayed patterns per section, or None when they are not known.

        Fast Config shows a compiled frame; the editable state does not
        describe it, so nothing is claimed there (the configuration names it).
        """
        try:
            session = self._slm_qt_session(slm_key)
            if not session.editor_writes_allowed:
                return None
            runtime = session.runtime
            sections = {}
            for address in self.slm_host_bridge.section_addresses():
                if address.slm_key != slm_key:
                    continue
                sections[str(address.section_key)] = section_pattern_record(
                    runtime.get_section_state_copy(address.section_key).to_dict())
            return sections
        except Exception:
            self._debugRecording("SLM patterns unavailable for recordings")
            return None

    def _recordingState(self) -> dict:
        state = self.getComponentState()
        record = {}
        for slm_key, entry in (state.get("slms") or {}).items():
            name = str(slm_key).replace(":", "_")  # ":" separates key segments
            values = {
                _controlModeAttr: state.get("controlMode"),
                _configNameAttr: entry.get("configName"),
                _configPathAttr: (None if entry.get("configPath") is None
                                  else str(entry["configPath"])),
                _focalLengthsAttr: {str(section): float(value) for section, value
                                    in (entry.get("focalLengths") or {}).items()},
                _observationPlaneAttr: state.get("observationPlane"),
                _patternsAttr: self._recordedPatterns(slm_key),
            }
            for attr, value in values.items():
                record[(_attrCategory, name, attr)] = value
        return record

    def _publishRecordingState(self) -> None:
        """Record each SLM with every recording (``SLM:<setup key>:...``).

        Runs on the SLM Qt owner thread (bridge signals, construction), as
        SLMCore's host API requires. Reads only; nothing listens for the keys,
        so writing them never uploads a frame. Best effort: a value that
        cannot be read or stored is left out and the panel goes on. Nothing
        is published when the bridge's changes cannot be followed
        (:meth:`_followSlmStateForRecording`).
        """
        if self.__dict__.get("_recordingStateFollowed", True) is False:
            return          # it could not be kept current: nothing is claimed
        try:
            sharedAttrs = getattr(self.__dict__.get("_commChannel"), "sharedAttrs", None)
            if sharedAttrs is None or self.__dict__.get("slm_host_bridge") is None:
                return
            record = self._recordingState()
        except Exception:
            self._debugRecording("SLM state unavailable for recordings")
            return
        self.__dict__["_recordingStatePublishedAt"] = time.monotonic()
        published = self.__dict__.setdefault("_publishedRecordingState", {})
        for key, value in record.items():
            if key in published and published[key] == value:
                continue
            try:
                sharedAttrs[key] = copy.deepcopy(value)
                published[key] = value
            except Exception:
                self._debugRecording(f"Could not publish {key}")

    @staticmethod
    def _normalizeFocal(value):
        if isinstance(value, bool):
            raise ValueError('Focal length must be a finite number')
        result = float(value)
        if not math.isfinite(result):
            raise ValueError('Focal length must be finite')
        return result

    @staticmethod
    def _focal_binding(value):
        """Normalize canonical bindings; raw focal readback is a fixed value."""
        if not isinstance(value, dict):
            value = {'kind': 'fixed', 'value': value}
        result = normalizeBinding(value)
        if result['kind'] == 'fixed':
            result['value'] = SLMsController._normalizeFocal(result['value'])
        elif result['reference'] != 'configuration':
            raise ValueError('Unsupported SLM focal reference')
        return result

    def _focalSpec(self, address, entry=None):
        def reference(key):
            if key != 'configuration':
                raise ValueError('Unsupported SLM focal reference')
            # A saved configuration is loaded before application. During
            # read-only verification/conflict checks do not resolve against a
            # different loaded configuration or load one as a side effect.
            if entry and any(k in entry for k in ('configPath', 'configName', 'config')):
                # No configuration was selected in the captured state.
                if entry.get('configPath') or entry.get('configName') or entry.get('config'):
                    path = self._resolve_setup_mode_config_path(address.slm_key, entry)
                    loaded = self._slm_qt_session(address.slm_key).current_config_path
                    if not path or not loaded or os.path.normcase(os.path.abspath(str(path))) != os.path.normcase(os.path.abspath(str(loaded))):
                        raise ValueError('Saved SLM configuration is not loaded; focal target cannot be verified')
            try:
                return self.slm_host_bridge.get_config_focal_length(address)
            except KeyError as exc:
                raise ReferenceUnavailable('Configuration focal length is unavailable') from exc
        # Match SLMHostBridge._verify_focal: a value accepted by the host's
        # readback verification must not immediately appear Modified.
        return BindingSpec(reference, self._normalizeFocal,
                           lambda a, b: math.isclose(a, b, rel_tol=0, abs_tol=1e-9))

    def prepareSetupModeState(self, fullState, *, captureOptions=None, previousState=None,
                              _selectedItems=None):
        from slmcore import SLMSectionAddress

        result = copy.deepcopy(fullState or {})
        # An unset plane is live readback, not a selectable preset value.
        if result.get("observationPlane") is None:
            result.pop("observationPlane", None)
        previous = (previousState or {}).get('slms') or {}
        for key, entry in (result.get('slms') or {}).items():
            old = (previous.get(key) or {}).get('focalLengths') or {}
            for section, current in (entry.get('focalLengths') or {}).items():
                if _selectedItems is not None and f'slm/{key}/focal/{section}' not in _selectedItems:
                    continue
                address = SLMSectionAddress(key, section)
                options = (captureOptions or {}).get('bindings', {}).get(f'slm/{key}/focal/{section}', {})
                entry['focalLengths'][section] = captureBinding(
                    current, self._focalSpec(address, entry),
                    previousBinding=self._focal_binding(old[section]) if section in old else None,
                    **options)
        return result

    def prepareScopedSetupModeState(self, fullState, *, captureOptions=None,
                                    previousState=None, selectedItems=None):
        state = self.prepareSetupModeState(fullState, captureOptions=captureOptions,
            previousState=previousState, _selectedItems=selectedItems)
        if selectedItems is not None:
            if OBSERVATION_ITEM in selectedItems and 'observationPlane' not in state:
                raise ValueError('Select an observation plane before capturing this setting')
            state = self.selectSetupModeStateItems(state, selectedItems=selectedItems)
            missing = set(selectedItems) - set(self.getSetupModeExpectedItemValues(state))
            if missing:
                raise ValueError(f"Cannot capture unavailable SLM setup values: {sorted(missing)}")
        return state, []

    def getSetupModeStateItems(self):
        from slmcore.qt import SLMControlMode

        bridge = self.slm_host_bridge
        interfaces = bridge.setup_mode_interfaces()
        try:
            planes = bridge.measurement_planes()
        except Exception:
            planes = ()
        # Section names are presentation metadata and can change independently
        # of the available controls; include them in the cached signature.
        by_slm = {}
        titles = {}
        for entry in interfaces:
            address = entry.address
            by_slm.setdefault(address.slm_key, []).append(entry)
            section_name = address.section_key
            session = self._slm_qt_sessions.get(address.slm_key)
            title_for = getattr(getattr(session, 'section_host', None),
                                'section_title', None)
            if callable(title_for):
                try:
                    title = title_for(address.section_key)
                    if isinstance(title, str) and title.strip():
                        section_name = title.strip()
                except Exception:
                    pass  # Missing presentation metadata must not hide controls.
            titles[(address.slm_key, address.section_key)] = section_name
        # Only Setup Mode descriptors are cached. Availability and policy are
        # checked cheaply on each request; live focal values are never cached.
        signature = (tuple(self._slm_display_names.items()), interfaces,
                     tuple(titles.items()), tuple(planes))
        if signature == getattr(self, '_setup_mode_item_cache_signature', None):
            return self._setup_mode_item_cache

        items = [SetupModeStateItemSpec(
            id='slm/control_mode', label='SLM control mode', section='General',
            description='Control mode shared by every SLMCore session.',
            editor={'kind': 'enum', 'choices': [
                {'label': 'Editor', 'value': SLMControlMode.EDITOR.value},
                {'label': 'Fast Config', 'value': SLMControlMode.FAST_CONFIG.value},
            ]},
        )]
        if planes:
            items.append(SetupModeStateItemSpec(
                id=OBSERVATION_ITEM, label='Observation plane', section='General',
                description='Shared measurement context for all SLMs and sections. '
                            'Does not move any optical hardware.',
                editor={'kind': 'enum', 'choices': [
                    {'label': name, 'value': name} for name in planes
                ]},
            ))
        for slm_key, slm_name in self._slm_display_names.items():
            items.append(SetupModeStateItemSpec(
                id=f'slm/{slm_key}/config', label='Configuration',
                section=slm_name,
                description=f'Loaded configuration for SLM "{slm_name}".',
            ))
            for entry in by_slm.get(slm_key, ()):
                section_key = entry.address.section_key
                section_name = titles[(slm_key, section_key)]
                if entry.focal_writable:
                    items.append(SetupModeStateItemSpec(
                        id=f'slm/{slm_key}/focal/{section_key}',
                        label=f'{section_name} — Focal length',
                        section=slm_name,
                        description='Specific value (mm) or the loaded SLM configuration value. '
                                    'Requires Editor mode and host permission.',
                        editor={'kind': 'scalar_binding', 'binding': True,
                                'referenceKey': 'reference', 'valueKey': 'value',
                                'choices': [{'label': 'Configuration', 'value': 'configuration'}],
                                'unit': ' mm', 'minimum': -1e12,
                                'maximum': 1e12, 'decimals': 6},
                    ))
        self._setup_mode_item_cache_signature = signature
        self._setup_mode_item_cache = tuple(items)
        return self._setup_mode_item_cache

    def getSetupModeStateItemValues(self, state: dict) -> dict[str, object]:
        values = {}
        available = {spec.id for spec in self.getSetupModeStateItems()}
        if 'controlMode' in (state or {}) and 'slm/control_mode' in available:
            values['slm/control_mode'] = state['controlMode']
        if OBSERVATION_ITEM in available:
            if 'observationPlane' in (state or {}):
                values[OBSERVATION_ITEM] = state['observationPlane']
        for slm_key, slm_state in ((state or {}).get('slms') or {}).items():
            if not isinstance(slm_state, dict):
                continue
            item = f'slm/{slm_key}/config'
            if item in available and any(key in slm_state for key in ('configName', 'configPath', 'config')):
                values[item] = slm_state.get('configName') or slm_state.get('configPath') or (slm_state.get('config') or {}).get('path')
            for section_key, value in (slm_state.get('focalLengths') or {}).items():
                item = f'slm/{slm_key}/focal/{section_key}'
                if item in available:
                    values[item] = self._focal_binding(value)
        return values

    def getSetupModeBindingItems(self, state):
        from slmcore import SLMSectionAddress

        return {f'slm/{key}/focal/{section}': BindingItem(
                    self._focal_binding(binding),
                    self._focalSpec(SLMSectionAddress(key, section), entry))
                for key, entry in ((state or {}).get('slms') or {}).items()
                for section, binding in (entry.get('focalLengths') or {}).items()}

    def getSetupModeFullBindingEditors(self, state):
        # Expose saved focal bindings and the global plane for whole-component
        # presets, without changing their ownership.
        values = self.getSetupModeStateItemValues(state)
        return {spec.id: {**asdict(spec), 'value': values[spec.id]}
                for spec in self.getSetupModeStateItems()
                if spec.id in values and ((spec.editor or {}).get('binding')
                                          or spec.id == OBSERVATION_ITEM)}

    def getSetupModeUnavailableExpectedItems(self, state):
        unavailable = {}
        if 'observationPlane' in (state or {}):
            try:
                available = state['observationPlane'] in self.slm_host_bridge.measurement_planes()
            except Exception:
                available = False
            if not available:
                unavailable[OBSERVATION_ITEM] = 'Saved observation plane is unavailable'
        for key, entry in ((state or {}).get('slms') or {}).items():
            if any(field in entry for field in ('configPath', 'configName', 'config')):
                if key not in self._slm_display_names or not self._resolve_setup_mode_config_path(key, entry):
                    unavailable[f'slm/{key}/config'] = 'Saved configuration is unavailable'
        return unavailable

    def getSetupModeExpectedItemValues(self, state):
        values = self.getSetupModeStateItemValues(state)
        if 'controlMode' in (state or {}):
            values['slm/control_mode'] = state['controlMode']
        if 'observationPlane' in (state or {}):
            values[OBSERVATION_ITEM] = state['observationPlane']
        for key, entry in ((state or {}).get('slms') or {}).items():
            if any(field in entry for field in ('configPath', 'configName', 'config')):
                item = f'slm/{key}/config'
                # Compare resolved paths rather than just basenames: two files
                # in different folders can share a name.
                path = self._resolve_setup_mode_config_path(key, entry) if key in self._slm_display_names else None
                values[item] = (os.path.normcase(os.path.abspath(path)) if path else
                                entry.get('configName') or entry.get('configPath'))
        return values

    def getSetupModeObservedItemValues(self, rawState):
        actual = self.getSetupModeStateItemValues(rawState)
        if actual.get(OBSERVATION_ITEM) is None:
            actual.pop(OBSERVATION_ITEM, None)
        for key, entry in ((rawState or {}).get('slms') or {}).items():
            item = f'slm/{key}/config'
            if item in actual:
                path = entry.get('configPath')
                if path:
                    actual[item] = os.path.normcase(os.path.abspath(path))
                else:
                    actual.pop(item, None)
            for section, value in (entry.get('focalLengths') or {}).items():
                item = f'slm/{key}/focal/{section}'
                if item in actual:
                    actual[item] = value
            try:
                upload_error = self._slm_qt_session(key).last_upload_error
            except Exception:
                upload_error = None
            if upload_error is not None:
                for item in tuple(actual):
                    if item == f'slm/{key}/config' or item.startswith(f'slm/{key}/focal/'):
                        actual.pop(item, None)
        return actual

    def requiresSetupModeRevalidation(self, state, *, selectedItems=None):
        # Local SLM edits can change any of these controls independently of
        # Setup Modes. Recheck before a workflow skips a previously clean mode.
        return bool(self.getSetupModeExpectedItemValues(state) if selectedItems is None
                    else selectedItems)

    def getSetupModeComparisonValues(self, savedState, liveState):
        wanted, actual = comparisonValues(self.getSetupModeBindingItems(savedState),
                                          self.getSetupModeObservedItemValues(liveState),
                                          self.getSetupModeExpectedItemValues(savedState))
        for item, reason in self.getSetupModeUnavailableExpectedItems(savedState).items():
            wanted.setdefault(item, reason)
            actual.pop(item, None)
        return wanted, actual

    def selectSetupModeStateItems(
        self, state: dict, *, selectedItems: list[str], previousState: dict | None = None
    ) -> dict:
        del previousState
        source = (state or {}).get('slms') or {}
        projected = {'slms': {}}
        available = {spec.id for spec in self.getSetupModeStateItems()}
        for item in selectedItems:
            if item == OBSERVATION_ITEM:
                if 'observationPlane' in (state or {}):
                    projected['observationPlane'] = state['observationPlane']
                continue
            if item not in available:
                continue
            if item == 'slm/control_mode':
                if 'controlMode' in (state or {}):
                    projected['controlMode'] = state['controlMode']
                continue
            parts = item.split('/', 3)
            if len(parts) < 3 or parts[0] != 'slm':
                continue
            slm_key, kind = parts[1], parts[2]
            current = source.get(slm_key)
            if not isinstance(current, dict):
                continue
            saved = projected['slms'].setdefault(slm_key, {})
            saved['slmName'] = current.get('slmName', self._slm_display_names.get(slm_key))
            if kind == 'config':
                for field in ('configPath', 'configName', 'config'):
                    if field in current:
                        saved[field] = copy.deepcopy(current[field])
            elif len(parts) == 4 and kind == 'focal':
                value = (current.get('focalLengths') or {}).get(parts[3])
                if value is not None:
                    saved.setdefault('focalLengths', {})[parts[3]] = self._focal_binding(value)
        return projected

    def patchSetupModeStateItemValues(self, state: dict, values: dict[str, object]) -> dict:
        from slmcore.qt import SLMControlMode
        from slmcore import SLMSectionAddress

        patched = copy.deepcopy(state or {'slms': {}})
        available = {item.id for item in self.getSetupModeStateItems()}
        for item, value in values.items():
            if item not in available:
                raise ValueError(f'Unavailable SLM setup item {item!r}')
            if item == 'slm/control_mode':
                patched['controlMode'] = SLMControlMode.normalize(value).value
                continue
            if item == OBSERVATION_ITEM:
                if value not in self.slm_host_bridge.measurement_planes():
                    raise ValueError(f'Unknown measurement observation plane {value!r}')
                patched['observationPlane'] = value
                continue
            parts = item.split('/', 3)
            if len(parts) != 4 or parts[2] != 'focal':
                raise ValueError(f'SLM setup item {item!r} is not directly editable')
            slm_key, _, section_key = parts[1:]
            destination = patched.setdefault('slms', {}).setdefault(slm_key, {})
            focals = destination.setdefault('focalLengths', {})
            prior = focals.get(section_key)
            focals[section_key] = editBinding(
                self._focal_binding(value),
                self._focalSpec(SLMSectionAddress(slm_key, section_key), destination),
                previousBinding=self._focal_binding(prior) if prior is not None else None)
        return patched

    def applySetupModeState(
        self, state: dict, *, applyMode: ComponentStateApplyMode = ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=None,
    ) -> list[str]:
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        available = {spec.id for spec in self.getSetupModeStateItems()}
        if OBSERVATION_ITEM in selectedItems:
            if 'observationPlane' not in state:
                raise ValueError('No saved global observation plane; edit the preset')
            self._validate_saved_observation_plane(state)
        unknown = [item_id for item_id in selectedItems if item_id not in available]
        if unknown:
            raise ValueError(f"Unavailable SLM setup items: {unknown}")
        projected = self.selectSetupModeStateItems(state, selectedItems=list(selectedItems))
        missing = set(selectedItems) - set(self.getSetupModeExpectedItemValues(projected))
        if missing:
            raise ValueError(f'Missing saved SLM setup values: {sorted(missing)}')
        return self.applyComponentState(projected, applyMode=applyMode)

    def mergeSetupModeState(self, oldState: dict | None, candidateState: dict,
                            *, selectedParts=None) -> dict:
        if selectedParts is None:
            return copy.deepcopy(candidateState)
        merged = copy.deepcopy(oldState or {'slms': {}})
        candidate = self.selectSetupModeStateItems(candidateState,
                                                   selectedItems=list(selectedParts or []))
        if 'controlMode' in candidate:
            merged['controlMode'] = candidate['controlMode']
        if 'observationPlane' in candidate:
            merged['observationPlane'] = candidate['observationPlane']
        for key, entry in candidate['slms'].items():
            saved = merged.setdefault('slms', {}).setdefault(key, {})
            saved.update({k: copy.deepcopy(v) for k, v in entry.items()
                          if k != 'focalLengths'})
            if 'focalLengths' in entry:
                saved.setdefault('focalLengths', {}).update(copy.deepcopy(entry['focalLengths']))
        return merged

    def applyComponentState(
        self,state: dict,*,applyMode: ComponentStateApplyMode,
    ) -> list[str]:
        if applyMode == ComponentStateApplyMode.STARTUP_RESTORE:
            return []
        if applyMode != ComponentStateApplyMode.SETUP_MODE_APPLY:
            raise ValueError(f"Unsupported SLMs apply mode: {applyMode}")
        return self._apply_setup_mode_state_to_sessions(state)

    def describeComponentState(self,state: dict) -> list[str]:
        slms = (state or {}).get("slms") or {}
        summaries = []
        if 'controlMode' in (state or {}):
            summaries.append(f"  Control mode: {state['controlMode']}")
        if 'observationPlane' in (state or {}):
            summaries.append(f"  Observation plane: {state['observationPlane']}")
        for key, entry in sorted(slms.items()):
            name = entry.get('slmName') or key
            if any(field in entry for field in ('configName', 'configPath', 'config')):
                config = entry.get('configName') or entry.get('configPath')
                summaries.append(f"  {name}: {config or 'None'}")
            for section, value in (entry.get('focalLengths') or {}).items():
                binding = self._focal_binding(value)
                text = ('Follow Configuration' if binding['kind'] == 'follow'
                        else f"{binding['value']:g} mm")
                summaries.append(f"  {name}/{section}: {text}")
        return summaries or ["  no SLM state"]

    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None=None,
    ) -> list[dict]:
        return []

    def _validate_saved_observation_plane(self, state):
        if 'observationPlane' in state:
            plane = state['observationPlane']
            if plane not in self.slm_host_bridge.measurement_planes():
                raise ValueError(f'Unknown or unavailable SLM observation plane {plane!r}')

    def _apply_setup_mode_state_to_sessions(self, state: dict) -> list[str]:
        from slmcore.qt import SLMControlMode
        from slmcore import SLMSectionAddress

        if not isinstance(state, dict) or not isinstance(state.get('slms', {}), dict):
            raise ValueError('Saved SLM state must contain a dictionary of SLMs')
        bridge = self.slm_host_bridge
        self._validate_saved_observation_plane(state)
        requested_mode = state.get('controlMode')
        if requested_mode is not None:
            requested_mode = SLMControlMode.normalize(requested_mode)
        saved_slms = state.get('slms') or {}
        changing_parameters = any(
            entry.get('focalLengths')
            for entry in saved_slms.values() if isinstance(entry, dict)
        )
        # Avoid partially applying a mode that cannot update parameters in Fast.
        if changing_parameters and (requested_mode or bridge.control_mode) is SLMControlMode.FAST_CONFIG:
            raise RuntimeError('SLM focal controls require Editor mode; '
                               'choose Editor separately before applying this preset')
        if requested_mode is not None and bridge.control_mode is not requested_mode:
            bridge.set_control_mode(requested_mode)
        errors = []
        warnings = []
        for saved_key, entry in saved_slms.items():
            if not isinstance(entry, dict):
                errors.append(f'SLM {saved_key}: invalid saved state')
                continue
            # Old experimental saved state combined focal/observation and
            # nested control mode into the config item. Do not silently ignore
            # those instructions or reinterpret them as the new narrow items.
            if 'observation' in entry or 'controlMode' in entry or 'measurementPlanes' in entry:
                errors.append(f'SLM {saved_key}: outdated setup-mode SLM state; '
                              'reselect control mode and the global observation item')
                continue
            slm_key = saved_key
            if slm_key not in self._slm_display_names:
                name = entry.get('slmName')
                matches = [key for key, label in self._slm_display_names.items()
                           if name in (key, label)]
                slm_key = matches[0] if len(matches) == 1 else None
            if slm_key not in self._slm_display_names:
                errors.append(f'SLM {saved_key} is unavailable')
                continue
            if any(key in entry for key in ('configPath', 'configName', 'config')):
                path = self._resolve_setup_mode_config_path(slm_key, entry)
                if path is None:
                    errors.append(f'SLM {slm_key}: configuration unavailable')
                    continue
                try:
                    self._load_slm_configuration(slm_key, path)
                except Exception as error:
                    errors.append(f'SLM {slm_key}: {error}')
                    continue
            for section, value in (entry.get('focalLengths') or {}).items():
                address = SLMSectionAddress(slm_key, section)
                try:
                    binding = self._focal_binding(value)
                    effective = resolveBinding(binding, self._focalSpec(address))
                    if not effective.available:
                        raise ValueError(effective.reason)
                    warnings.extend(f'SLM {slm_key}/{section}: {w}' for w in effective.warnings)
                    if binding['kind'] == 'follow' and not effective.warnings:
                        bridge.restore_config_focal_length(address)
                    else:
                        bridge.set_focal_length(address, effective.value)
                except Exception as error:
                    errors.append(f'SLM {slm_key}/{section}: focal not applied: {error}')
        if errors:
            # Setup Mode core records raised hardware-critical exceptions as
            # component failures; warning strings alone aren't sufficient.
            raise RuntimeError('; '.join(errors + warnings))
        if 'observationPlane' in state:
            bridge.set_measurement_plane(state['observationPlane'])
        return warnings

    def _load_slm_configuration(self, slm_key: str, path: str) -> str:
        """Shared strict load for scripting and Setup Modes.

        Setup Mode upload verification remains in its observed-state readback;
        scripting additionally checks the session's last upload error.
        """
        from slmcore.qt import SLMControlMode

        session = self._slm_qt_session(slm_key)
        fast = self.slm_host_bridge.control_mode is SLMControlMode.FAST_CONFIG
        ok = (session.activate_compiled_config(path) if fast else session.load_config(
            path, confirm_layout_change=False,
            calibration_mismatch_policy='reject', correction_mismatch_policy='reject',
            show_error=False, require_complete=True))
        if not ok:
            raise RuntimeError('configuration load failed')
        loaded = session.fast_config_path if fast else session.current_config_path
        if (not loaded or os.path.normcase(os.path.abspath(str(loaded)))
                != os.path.normcase(os.path.abspath(str(path)))):
            raise RuntimeError('loaded config path could not be verified')
        return str(loaded)

    def _resolve_setup_mode_config_path(
        self,slm_key: str,slm_state: Mapping[str,Any],
    ) -> str | None:
        config_path = slm_state.get("configPath")
        config_name = slm_state.get("configName")
        config = slm_state.get("config",{})
        if isinstance(config,Mapping):
            config_path = config_path or config.get("path")
            if config_path and config_name is None:
                config_name = os.path.basename(str(config_path))
        candidates = []
        if config_path:
            candidates.append(Path(str(config_path)))
        if config_name:
            try:
                candidates.append(
                    Path(self._slm_qt_session(slm_key).resolve_config_path(config_name))
                )
            except Exception:
                pass
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        return None

    # ------------------------------------------------------------------
    # Construction / host adapters
    # ------------------------------------------------------------------

    def _initialize_storage(self, workspace_type) -> None:
        # ImSwitch owns only the root. slmcore owns the standard workspace
        # layout below it (configs/, corrections/, calibrations/).
        self._slm_dir = os.path.join(dirtools.UserFileDirs.Root,"imcontrol_slm")
        self._workspace = workspace_type(self._slm_dir)

    def _initialize_slms(self) -> None:
        # The ImSwitch setup key is the canonical logical SLM key. It is not
        # derived from the human-readable display name.
        for slm_key,slm_manager in self._master.slmsManager:
            try:
                self._initialize_slm(str(slm_key),slm_manager)
            except ImportError:
                raise
            except Exception as error:
                self.__logger.error(traceback.format_exc())
                self._widget.show_error(
                    "SLM initialization failed",
                    f"Could not initialize '{slm_key}':\n{error}",
                )

    def _initialize_slm(self,slm_key: str,slm_manager: Any) -> None:
        """Prepare one SLM completely, then atomically commit it to ImSwitch."""
        slm_info = slm_manager.slmInfo
        if slm_info is None:
            raise ValueError(f"SLM '{slm_key}' has no slmInfo")
        if slm_key in self._slm_display_names:
            raise KeyError(f"SLM key {slm_key!r} is already initialized")

        definition,startup_preferences = self._read_slm_configuration(
            slm_key,slm_info,
        )
        display_name = definition.identity.display_name or slm_key
        host_services = self._create_host_services(
            slm_key=slm_key,
            slm_manager=slm_manager,
        )
        qt_session,panel = self._slm_qt_factory.create(
            definition=definition,
            startup_preferences=startup_preferences,
            on_startup_preferences_changed=(
                lambda preferences,key=slm_key,info=slm_info:
                    self._save_startup_preferences_for(key,info,preferences)
            ),
            host_services=host_services,
            interaction_settings=self._interaction_settings,
            auto_upload_frame=True,
        )

        # Commit only after reusable construction has completed successfully.
        try:
            self._widget.add_slm(
                slm_key=slm_key,slm_name=display_name,panel=panel,
            )
            self._slm_display_names[slm_key] = display_name
            self._slm_infos[slm_key] = slm_info
            self._slm_qt_sessions[slm_key] = qt_session
            self._slm_qt_group.add_session(qt_session,key=slm_key)
            self._install_session_signals(slm_key,qt_session)
            self._install_device_status_sync(slm_key,slm_manager,qt_session)
        except Exception:
            self._remove_device_status_sync(slm_key)
            self._slm_qt_group.remove_session(slm_key)
            self._widget.remove_slm(slm_key)
            self._slm_display_names.pop(slm_key,None)
            self._slm_infos.pop(slm_key,None)
            self._slm_qt_sessions.pop(slm_key,None)
            try:
                qt_session.dispose()
            finally:
                panel.deleteLater()
            raise

        # Device initialization is a recoverable runtime side effect. It occurs
        # only after the SLM is fully mounted and registered with the host.
        qt_session.initialize_device(show_error=False)

    def closeEvent(self):
        self._dispose_slm_sessions()
        parent_close = getattr(super(),"closeEvent",None)
        if callable(parent_close):
            return parent_close()
        return True

    def __del__(self) -> None:
        try:
            self._dispose_slm_sessions()
        except Exception:
            pass

    def _dispose_slm_sessions(self) -> None:
        if getattr(self, "_sessions_disposed", False):
            return
        self._sessions_disposed = True
        timer = self.__dict__.get("_recordingStateTimer")
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
        bridge = getattr(self, "slm_host_bridge", None)
        if bridge is not None:
            bridge.dispose()
            self.slm_host_bridge = None

        coordinator=getattr(self,"_slm_workspace_coordinator",None)
        if coordinator is not None:
            try:
                coordinator.dispose()
            except Exception:
                self.__logger.error(traceback.format_exc())
            self._slm_workspace_coordinator=None

        for slm_key,qt_session in tuple(getattr(self, "_slm_qt_sessions", {}).items()):
            self._remove_device_status_sync(slm_key)
            try:
                self._slm_qt_group.remove_session(slm_key)
            except Exception:
                pass
            try:
                qt_session.dispose()
            except Exception:
                self.__logger.error(traceback.format_exc())
        getattr(self, "_slm_qt_sessions", {}).clear()
        group = getattr(self, '_slm_qt_group', None)
        if group is not None:
            group.dispose()

    def on_control_mode_requested(self,mode: Any) -> None:
        if not self._slm_qt_group.set_control_mode(mode):
            self._widget.set_control_mode(self._slm_qt_group.control_mode)

    def on_workspace_requested(self) -> None:
        from slmcore import SLMSectionAddress

        coordinator=self._slm_workspace_coordinator
        slm_key=self._widget.current_slm_key()
        if slm_key and self._slm_qt_group.contains(slm_key):
            session=self._slm_qt_group.session(slm_key)
            section_key=session.section_host.current_section_key()
            if section_key is None and session.runtime.section_keys:
                section_key=session.runtime.section_keys[0]
            if section_key is not None:
                coordinator.open(SLMSectionAddress(slm_key,section_key))
                return
        coordinator.open()

    def _create_host_services(
        self,
        *,
        slm_key: str,
        slm_manager: Any,
    ) -> SLMHostServices:
        from slmcore.host import SLMHostServices

        return SLMHostServices(
            host_name="ImSwitch",
            device=self._create_device_provider(slm_key,slm_manager),
            measurement_provider=_SlmMeasurementProvider(
                master=self._master,comm_channel=self._commChannel,
                measurement_factory=self._measurement_factory,
                guard_maintenance=bool(getattr(slm_manager,"requires_device_connection",False)),
            ),
        )

    @staticmethod
    def _read_slm_configuration(
        slm_key: str,slm_info: Any,
    ) -> tuple[SLMDefinition,SLMStartupPreferences]:
        definition_data = getattr(slm_info, "definition", None)
        if not isinstance(definition_data, Mapping) or not definition_data:
            raise ValueError(
                f"SLM {slm_key!r} has no canonical 'definition' mapping. "
                "For a legacy setup, close ImSwitch and run "
                "python tools/migrate_slmcore.py --dry-run, then --apply "
                "from the ImSwitch repository. See docs/slmcore-migration.md."
            )

        from slmcore import SLMDefinition, SLMStartupPreferences

        definition = SLMDefinition.from_dict(definition_data, key=slm_key)

        preferences = SLMStartupPreferences.from_dict(
            getattr(slm_info, "startup_preferences", None) or {}
        )

        return definition, preferences

    def _install_session_signals(
        self,slm_key: str,qt_session: SLMQtSession,
    ) -> None:
        qt_session.sigError.connect(
            lambda title,error,key=slm_key:
                self._on_session_error(key,title,error)
        )
        qt_session.sigInteractionSettingsChanged.connect(
            self.on_interaction_settings_changed,
        )

    def _install_device_status_sync(self, slm_key, manager, session):
        """Bridge external USB recovery/faults to the reusable Qt session."""
        subscribe = getattr(manager, 'addStatusListener', None)
        set_allowed = getattr(manager, 'setReconnectAllowed', None)
        if not callable(subscribe) or not callable(set_allowed):
            return  # DVI and adapters without a runtime lifecycle are unchanged.

        needs_reapply = False

        def refresh():
            nonlocal needs_reapply
            if (getattr(self, '_sessions_disposed', False)
                    or self._slm_qt_sessions.get(slm_key) is not session):
                return
            connected = session.host_services.device.can_upload_frame
            session.panel.set_connection_state(connected)
            session.calibration_manager.refresh_live_acquisition_all()
            if connected and manager.currently_displayed is None:
                # Hardware Status reconnect is connection-only, unlike an
                # explicit Connect in the SLMCore panel. Never upload here.
                session.panel.set_status(
                    'Reconnected; reapply the desired SLM pattern.', warning=True)
                needs_reapply = True
            elif needs_reapply:
                # Clear our own recovery reminder when the first real upload
                # succeeds; do not mask SLMCore's upload error on a fault.
                if connected:
                    session.panel.set_status('SLM pattern uploaded.')
                elif session.last_upload_error is None:
                    session.panel.set_status('USB SLM disconnected.')
                needs_reapply = False

        def status_changed(_name):
            # Always queue: even a GUI-originated status change may occur in
            # the middle of SLMCore's connect/upload transaction.
            self._invokeOnControllerThread(refresh)

        # This public SLMCore availability includes CGH computation, automatic
        # feedback and embedded calibration workflows. Keep its value cached
        # on the manager so worker threads never access Qt objects.
        set_allowed(session.can_change_control_mode)
        session.sigControlModeAvailabilityChanged.connect(set_allowed)
        self._slm_device_subscriptions[slm_key] = (manager, status_changed, session, set_allowed)
        subscribe(status_changed)

    def _remove_device_status_sync(self, slm_key):
        subscription = getattr(self, '_slm_device_subscriptions', {}).pop(slm_key, None)
        if subscription is None:
            return
        manager, listener, session, set_allowed = subscription
        manager.removeStatusListener(listener)
        try:
            session.sigControlModeAvailabilityChanged.disconnect(set_allowed)
        except (TypeError, RuntimeError):
            pass
        set_allowed(True)

    # ------------------------------------------------------------------
    # ImSwitch-owned persistence of canonical SLM startup preferences
    # ------------------------------------------------------------------

    def _get_setup_slm_info(
        self,slm_key: str,fallback: Any | None=None,
    ):
        slm_info = (getattr(self._setupInfo,"slms",{}) or {}).get(slm_key)
        if slm_info is None:
            slm_info = fallback
        if slm_info is None:
            raise KeyError(f"Could not find SLM '{slm_key}' in setup info")
        return slm_info

    def _save_startup_preferences_for(
        self,
        slm_key: str,
        fallback: Any,
        preferences: SLMStartupPreferences,
    ) -> None:
        from slmcore import SLMStartupPreferences

        if not isinstance(preferences,SLMStartupPreferences):
            raise TypeError("preferences must be an SLMStartupPreferences")
        slm_info = self._get_setup_slm_info(slm_key,fallback)
        object.__setattr__(
            slm_info,"startup_preferences",preferences.to_dict(),
        )
        self._slm_infos[slm_key] = slm_info
        configfiletools.saveSetupInfo(
            self._widget._options, self._setupInfo,
            sections=[("slms", slm_key, "startup_preferences")],
        )

    # ------------------------------------------------------------------
    # Shared Qt policy / session lookup
    # ------------------------------------------------------------------

    def on_interaction_settings_changed(self,settings: Any) -> None:
        self._interaction_settings = settings
        for qt_session in tuple(self._slm_qt_sessions.values()):
            qt_session.set_interaction_settings(settings)

    def _slm_qt_session(self,slm_key: str) -> SLMQtSession:
        try:
            return self._slm_qt_sessions[slm_key]
        except KeyError as error:
            raise RuntimeError(
                f"SLM Qt session is not initialized for {slm_key!r}"
            ) from error

    def _on_session_error(
        self,slm_key: str,title: str,error: Any,
    ) -> None:
        trace = getattr(error,"traceback_text",None)
        detail = str(trace) if trace else f"{title}: {error}"
        self.__logger.error(f"[{slm_key}] {detail}")

    def _create_device_provider(
        self,slm_key: str,slm_manager: Any,
    ) -> SLMDeviceProvider:
        from slmcore.host import SLMDeviceProvider

        requires_connection = bool(
            getattr(slm_manager,"requires_device_connection",False)
        )

        def upload(frame):
            return self._master.slmsManager.execOn(
                slm_key,lambda manager:manager.upload_pattern(frame),
            )

        def connect_manager(manager):
            # A usable mock is not a physical connection. Retry real hardware
            # when the USB manager is already in fallback mode.
            reconnect = getattr(manager,"reconnect_to_device",None)
            if getattr(manager,"mockermode",False) and callable(reconnect):
                success,detail = reconnect()
            else:
                success,detail = manager.connect_to_device()
            connected = bool(getattr(manager,"connected",success)) and not bool(
                getattr(manager,"mockermode",False)
            )
            if not connected:
                detail = detail or getattr(manager,"connectionStatusSummary",None)
            return connected,detail

        def connect():
            return self._master.slmsManager.execOn(slm_key,connect_manager)

        def can_upload_frame():
            return self._master.slmsManager.execOn(
                slm_key,lambda manager: (
                    not getattr(manager,"mockermode",False)
                    and not getattr(manager,"connection_transition_active",False)
                    and (bool(getattr(manager,"connected",False)) if requires_connection
                         else bool(getattr(manager,"_windowShown",True)))
                ),
            )

        def disconnect():
            return self._master.slmsManager.execOn(
                slm_key,lambda manager:manager.close_device(),
            )

        return SLMDeviceProvider(
            upload_frame=upload,
            connect=(connect if requires_connection else None),
            disconnect=(disconnect if requires_connection else None),
            requires_explicit_connection=requires_connection,
            can_upload_frame=can_upload_frame,
        )

CURRENT_DETECTOR_LABEL = "Current detector"

class _SlmMeasurementProvider:
    """Adapt ImSwitch detector signals to slmcore's measurement capability."""

    def __init__(
        self,
        *,
        master: Any,
        comm_channel: Any,
        measurement_factory: Callable[..., Any],
        additional_sources: Callable[[],Sequence[str]] | None=None,
        preferred_fallback: Callable[[str,Sequence[str]],str | None] | None=None,
        timeout_ms: int=1000,
        guard_maintenance: bool=False,
    ) -> None:
        self._master = master
        self._comm_channel = comm_channel
        self._measurement_factory = measurement_factory
        self._additional_sources = additional_sources
        self._preferred_fallback = preferred_fallback
        self._timeout_ms = int(timeout_ms)
        self._guard_maintenance = guard_maintenance

    def available_sources(self,section_key: str) -> tuple[str,...]:
        del section_key
        names = []
        manager = getattr(self._master,"detectorsManager",None)
        if manager is not None:
            for method_name in (
                "getAllDeviceNames","getAllDetectorNames","getDeviceNames",
            ):
                method = getattr(manager,method_name,None)
                if not callable(method):
                    continue
                try:
                    values = method()
                except Exception:
                    continue
                if values is not None:
                    names.extend(str(value) for value in values)
                    break
            if not names:
                try:
                    names.extend(str(item[0]) for item in manager)
                except Exception:
                    pass

        callback = self._additional_sources
        if callable(callback):
            try:
                names.extend(str(value) for value in callback())
            except Exception:
                pass

        ordered = []
        seen = set()
        for value in names:
            name = str(value).strip()
            if name and name not in seen:
                ordered.append(name)
                seen.add(name)
        if not ordered:
            ordered.append(CURRENT_DETECTOR_LABEL)
        return tuple(ordered)

    def preferred_source(
        self,section_key: str,available: Sequence[str],
    ) -> str | None:
        available = tuple(str(value) for value in available)
        manager = getattr(self._master,"detectorsManager",None)
        if manager is not None:
            for method_name in (
                "getCurrentDetectorName","getCurrentDeviceName",
                "getCurrentDetector",
            ):
                method = getattr(manager,method_name,None)
                if not callable(method):
                    continue
                try:
                    value = method()
                except Exception:
                    continue
                name = self._detector_name(value)
                if name and (not available or name in available):
                    return name

        callback = self._preferred_fallback
        if callable(callback):
            try:
                name = callback(section_key,available)
            except Exception:
                name = None
            if name and (not available or str(name) in available):
                return str(name)

        if CURRENT_DETECTOR_LABEL in available:
            return CURRENT_DETECTOR_LABEL
        return available[0] if available else None

    def acquire(
        self,
        section_key: str,
        source: str,
        *,
        metadata: Mapping[str,Any] | None,
        on_result: Callable[[Any],None],
        on_error: Callable[[Exception],None],
    ):
        source = str(source or "").strip()
        if not source:
            raise ValueError("Select a detector before acquisition.")

        # USB SLM measurements must not overlap lifecycle maintenance. The
        # ticket lives until the one-shot frame, error, timeout or cancellation.
        gate = get_acquisition_gate() if self._guard_maintenance else None
        ticket = gate.admit(f"SLM measurement ({section_key})") if gate else None

        def release():
            if gate is not None:
                gate.release(ticket)  # idempotent, including cancellation after completion

        def finish(callback, value):
            try:
                callback(value)
            finally:
                release()

        def handle_image(
            detector=None,image=None,is_current_detector=None,timeout=False,
        ):
            if timeout:
                finish(on_error, TimeoutError(f"No image received from {source}."))
                return False
            if image is None or not self._matches(
                source,detector,bool(is_current_detector),section_key,
            ):
                return False
            try:
                emitted_name = self._detector_name(detector)
                measurement = self._measurement_factory(
                    image,
                    source="detector",
                    detector=(
                        emitted_name
                        if source == CURRENT_DETECTOR_LABEL and emitted_name
                        else source
                    ),
                    metadata=metadata,
                )
            except Exception as error:
                finish(on_error, error)
                return True
            finish(on_result, measurement)
            return True

        def wrapper_slot(detector,image,_init,_scale,is_current_detector):
            return handle_image(
                detector=detector,
                image=image,
                is_current_detector=is_current_detector,
            )

        wrapper_slot._timeout_handler = (
            lambda timeout=False:handle_image(timeout=timeout)
        )
        try:
            request = signaltools.OneShotConnection(
                signal=self._comm_channel.sigUpdateImage,
                slot=wrapper_slot,
                timeout_ms=self._timeout_ms,
                notify_timeout=True,
                wait_for_success=True,
            )
        except Exception:
            release()
            raise
        if gate is None:
            return request
        return _SlmMeasurementHandle(request, release)

    def _matches(
        self,
        requested: str,
        emitted_detector: Any,
        is_current_detector: bool,
        section_key: str,
    ) -> bool:
        if requested == CURRENT_DETECTOR_LABEL:
            return bool(is_current_detector)
        emitted = self._detector_name(emitted_detector)
        if emitted:
            return emitted == requested
        if not is_current_detector:
            return False
        available = self.available_sources(section_key)
        return self.preferred_source(section_key,available) == requested

    @staticmethod
    def _detector_name(value: Any) -> str | None:
        if value is None:
            return None
        if isinstance(value,str):
            text = value.strip()
            return text or None
        for attr in ("name","detectorName","deviceName"):
            item = getattr(value,attr,None)
            if item is not None and str(item).strip():
                return str(item).strip()
        text = str(value).strip()
        return text or None


class _SlmMeasurementHandle:
    """SLMCore's cancellation contract plus acquisition-ticket cleanup."""

    def __init__(self, request, release):
        self._request = request
        self._release = release

    def cancel(self):
        try:
            self._request.cancel()
        finally:
            self._release()


__all__ = ["SLMsController","CURRENT_DETECTOR_LABEL"]
