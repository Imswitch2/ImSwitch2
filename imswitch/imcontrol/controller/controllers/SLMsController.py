from __future__ import annotations

import copy
import os
import traceback
from pathlib import Path
from collections.abc import Callable, Mapping, Sequence
from typing import Any

try:
    from slmcore import SLMDefinition,SLMSectionAddress,SLMStartupPreferences,SLMWorkspace
    from slmcore.host import SLMDeviceProvider,SLMHostServices,create_image_measurement
    from slmcore.qt import (
        DEFAULT_RUNTIME_VIEW_INTERACTION_SETTINGS,
        SLMControlMode,SLMQtSession,SLMQtSessionFactory,SLMQtSessionGroup,
        SLMWorkspaceCoordinator,
    )
except ImportError as error:
    raise ImportError(
        'The SLMs panel requires SLMCore with Qt support. Install it with:\n'
        'python -m pip install "slmcore-microscopy[qt]==0.2.0"\n'
        f'{error}'
    ) from error

from .slm_host_bridge import SLMHostBridge
from ..basecontrollers import (
    ComponentStateApplyMode,
    ImConWidgetController,
    SetupModeApplyPriority,
    SetupModeStateItemSpec,
    StatefulComponentMixin,
)
from imswitch.imcommon.model import dirtools,initLogger, signaltools
from imswitch.imcontrol.model import configfiletools,getWidgetStatePersistence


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
        super().__init__(*args,**kwargs)
        self.__logger = initLogger(self)
        self._slm_display_names: dict[str,str] = {}
        self._slm_infos: dict[str,Any] = {}
        self._slm_qt_sessions: dict[str,SLMQtSession] = {}
        self._interaction_settings = DEFAULT_RUNTIME_VIEW_INTERACTION_SETTINGS

        self._initialize_storage()
        self._slm_qt_factory = SLMQtSessionFactory(
            workspace=self._workspace,
        )
        self._slm_qt_group = SLMQtSessionGroup(
            observation_plane_service=self._slm_qt_factory.observation_plane_service,
        )
        # One public subscription point for Setup Modes and future alignment tools.
        self.slm_host_bridge = SLMHostBridge(self._slm_qt_group, parent=self._widget)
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
        self._initialize_slms()
        if self._slm_display_names:
            getWidgetStatePersistence().register("SLMs",self)

    # ------------------------------------------------------------------
    # ImSwitch unified component state
    # ------------------------------------------------------------------

    def getComponentState(self) -> dict:
        """Capture active configuration references only, not SLM frame data."""
        slms = {}
        for key, name in self._slm_display_names.items():
            session = self._slm_qt_session(key)
            path = (session.fast_config_path
                    if session.control_mode is SLMControlMode.FAST_CONFIG
                    else session.current_config_path)
            slms[key] = {"slmName": name, "configPath": path,
                         "configName": os.path.basename(path) if path else None}
        return {"slms": slms}

    def getSetupModeStateItems(self):
        return [
            SetupModeStateItemSpec(
                id=f"slm/{slmKey}/config",
                label=f"{slmName} config",
                section="SLM configurations",
                description=f'Loaded configuration for SLM "{slmName}".',
            )
            for slmKey, slmName in self._slm_display_names.items()
        ]

    def getSetupModeStateItemValues(self, state: dict) -> dict[str, object]:
        values = {}
        for slmKey, slmState in ((state or {}).get('slms') or {}).items():
            if not isinstance(slmState, dict):
                continue
            value = slmState.get('configName') or slmState.get('configPath')
            values[f'slm/{slmKey}/config'] = value
        return values

    def selectSetupModeStateItems(
        self, state: dict, *, selectedItems: list[str], previousState: dict | None = None
    ) -> dict:
        source = (state or {}).get('slms') or {}
        projected = {'slms': {}}
        for item_id in selectedItems:
            parts = item_id.split('/')
            if len(parts) != 3 or parts[0] != 'slm' or parts[2] != 'config':
                continue
            slmKey = parts[1]
            if slmKey in source:
                projected['slms'][slmKey] = dict(source[slmKey])
        return projected

    def applySetupModeState(
        self, state: dict, *, applyMode: ComponentStateApplyMode, selectedItems=None
    ) -> list[str]:
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        available = {item.id for item in self.getSetupModeStateItems()}
        unknown = set(selectedItems) - available
        if unknown:
            raise ValueError(f'Unavailable SLM setup items: {sorted(unknown)}')
        projected = self.selectSetupModeStateItems(state, selectedItems=list(selectedItems))
        return self.applyComponentState(projected, applyMode=applyMode)

    def mergeSetupModeState(
        self, oldState: dict | None, candidateState: dict, *, selectedParts=None
    ) -> dict:
        if selectedParts is None:
            return copy.deepcopy(candidateState)
        merged = copy.deepcopy(oldState or {'slms': {}})
        merged.setdefault('slms', {})
        candidateSlms = (candidateState or {}).get('slms') or {}
        for item_id in selectedParts or []:
            parts = item_id.split('/')
            if len(parts) != 3 or parts[0] != 'slm' or parts[2] != 'config':
                continue
            slmKey = parts[1]
            if slmKey in candidateSlms:
                merged['slms'][slmKey] = copy.deepcopy(candidateSlms[slmKey])
        return merged

    def applyComponentState(self, state: dict, *, applyMode: ComponentStateApplyMode) -> list[str]:
        # SLMCore startup preferences are authoritative. Generic widget-state
        # restoration must never load or upload a different configuration.
        if applyMode == ComponentStateApplyMode.STARTUP_RESTORE:
            return []
        if applyMode != ComponentStateApplyMode.SETUP_MODE_APPLY:
            raise ValueError(f"Unsupported SLM apply mode: {applyMode}")
        errors = []
        for key, entry in (state.get("slms") or {}).items():
            if not isinstance(entry, Mapping):
                errors.append(f"SLM {key}: invalid saved configuration reference")
                continue
            if key not in self._slm_display_names:
                # Legacy controller used synthetic widget keys; resolve by the
                # saved logical name only when it is unambiguous.
                name = entry.get("slmName")
                matches = [k for k, label in self._slm_display_names.items()
                           if name in (k, label)]
                if len(matches) != 1:
                    errors.append(f"SLM {key}: unavailable")
                    continue
                key = matches[0]
            session = self._slm_qt_session(key)
            try:
                path = self._resolve_setup_mode_config_path(key, entry)
                if path is None:
                    raise ValueError("configuration unavailable")
                fast = session.control_mode is SLMControlMode.FAST_CONFIG
                ok = (session.activate_compiled_config(path) if fast else
                      session.load_config(path, confirm_layout_change=False,
                                          calibration_mismatch_policy="reject",
                                          correction_mismatch_policy="reject",
                                          show_error=False, require_complete=True))
                loaded = session.fast_config_path if fast else session.current_config_path
                if not ok or not loaded or Path(loaded).resolve() != Path(path).resolve():
                    raise RuntimeError("configuration load failed")
            except Exception as error:
                errors.append(f"SLM {key}: {error}")
        if errors:
            raise RuntimeError("; ".join(errors))
        return []

    def describeComponentState(self, state: dict) -> list[str]:
        return [f"  {entry.get('slmName') or key}: "
                f"{entry.get('configName') or entry.get('configPath') or 'None'}"
                for key, entry in sorted((state.get('slms') or {}).items())] or ['  no SLM state']

    def getComponentStateHazards(self, state, *, applyMode, context=None):
        return []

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

    def _initialize_storage(self) -> None:
        # ImSwitch owns only the root. slmcore owns the standard workspace
        # layout below it (configs/, corrections/, calibrations/).
        self._slm_dir = os.path.join(dirtools.UserFileDirs.Root,"imcontrol_slm")
        self._workspace = SLMWorkspace(self._slm_dir)

    def _initialize_slms(self) -> None:
        # The ImSwitch setup key is the canonical logical SLM key. It is not
        # derived from the human-readable display name.
        for slm_key,slm_manager in self._master.slmsManager:
            try:
                self._initialize_slm(str(slm_key),slm_manager)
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
        except Exception:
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
        return SLMHostServices(
            host_name="ImSwitch",
            device=self._create_device_provider(slm_key,slm_manager),
            measurement_provider=_SlmMeasurementProvider(
                master=self._master,comm_channel=self._commChannel,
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
        additional_sources: Callable[[],Sequence[str]] | None=None,
        preferred_fallback: Callable[[str,Sequence[str]],str | None] | None=None,
        timeout_ms: int=1000,
    ) -> None:
        self._master = master
        self._comm_channel = comm_channel
        self._additional_sources = additional_sources
        self._preferred_fallback = preferred_fallback
        self._timeout_ms = int(timeout_ms)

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

        def handle_image(
            detector=None,image=None,is_current_detector=None,timeout=False,
        ):
            if timeout:
                on_error(TimeoutError(f"No image received from {source}."))
                return False
            if image is None or not self._matches(
                source,detector,bool(is_current_detector),section_key,
            ):
                return False
            try:
                emitted_name = self._detector_name(detector)
                measurement = create_image_measurement(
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
                on_error(error)
                return True
            on_result(measurement)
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
        return signaltools.OneShotConnection(
            signal=self._comm_channel.sigUpdateImage,
            slot=wrapper_slot,
            timeout_ms=self._timeout_ms,
            notify_timeout=True,
            wait_for_success=True,
        )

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


__all__ = ["SLMsController","CURRENT_DETECTOR_LABEL"]
