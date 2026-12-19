from collections.abc import Mapping
import weakref
from typing import Any, Dict

import numpy as np

from imswitch.imcommon.controller import MainController
from imswitch.imcommon.model import initLogger
from imswitch.improcess.model.processing_config import (
    is_live_display_in_imcontrol_enabled,
    load_processing_config,
    plugin_ids_from_config,
)
from imswitch.improcess.model.display_preferences import (
    IMAGE_DISPLAY_WINDOWS,
    DisplayPreferences,
    load_display_preferences,
    save_display_preferences,
)
from .CommunicationChannel import CommunicationChannel
from .GraphController import GraphController
from .ImageToolbarController import ImageToolbarController
from .ImProcessMainViewController import ImProcessMainViewController
from .PythonConsoleController import PythonConsoleController
from .ResultProcessorController import ResultProcessorController
from .basecontrollers import ImProcessWidgetControllerFactory


# Registry key for ImProcess's dock layout state. Distinct from imcontrol's
# 'GuiLayout' so both modules can persist their layouts side by side when
# enabled together.
_GUI_LAYOUT_STATE_KEY = 'ImProcessGuiLayout'
_ROI_MANAGER_STATE_KEY = 'ImProcessROIManager'


class ImProcessMainController(MainController):
    def __init__(self, mainView, moduleCommChannel, processingConfig=None):
        self.__mainView = mainView
        self.__moduleCommChannel = moduleCommChannel
        self.__logger = initLogger(self, tryInheritParent=False)
        self.__processingConfig = processingConfig
        # Set before anything that can fail: closeEvent runs on a controller
        # whose construction raised, and an AttributeError here hid the real
        # startup error behind a second one.
        self.__guiLayoutStateAdapter = None
        self.__roiManagerStateAdapter = None

        # Connect view signals
        self.__mainView.sigClosing.connect(self.closeEvent)
        self.__mainView.sigLoadProcessorRequested.connect(self._load_runtime_processor)
        try:
            self._connectNamedLayouts()
        except Exception as error:  # noqa: BLE001 - a menu never stops ImProcess starting
            self.__logger.warning(f'View > Layouts is not available: {error}')
        if hasattr(self.__mainView, 'sigLoadReconstructorRequested'):
            self.__mainView.sigLoadReconstructorRequested.connect(
                self._load_runtime_reconstructor
            )
        if hasattr(self.__mainView, 'sigReloadPluginsRequested'):
            self.__mainView.sigReloadPluginsRequested.connect(self._reload_user_plugins)

        # The image display is fixed for the session (the embedded viewer is
        # built into the main window), so it is read once, before any panel
        # that depends on the napari canvas is created.
        self.__imageDisplay = load_display_preferences().imageDisplay
        if hasattr(self.__mainView, 'setImageDisplayMode'):
            self.__mainView.setImageDisplayMode(self.__imageDisplay)
        if hasattr(self.__mainView, 'sigImageDisplayChosen'):
            self.__mainView.sigImageDisplayChosen.connect(self._imageDisplayChosen)

        # Initialize plugin registry
        self._initialize_plugins()
        self._register_startup_runtime_processors()
        self.__mainView.createStartupRuntimeAnalysisWidgets()
        self._refresh_runtime_processor_choices()
        self._refresh_reconstructor_choices()

        # Init communication channel and master controller
        self.__commChannel = CommunicationChannel()

        # A widget controller that has something to say to the operator and
        # no view of its own says it here; the main view owns the status bar.
        if hasattr(self.__mainView, 'showStatusMessage'):
            self.__commChannel.sigStatusMessage.connect(self.__mainView.showStatusMessage)

        # Bridge live results to imcontrol if enabled
        self.__commChannel.sigResultProduced.connect(self._onResultProduced)
        self.__commChannel.sigResultReplaced.connect(self._onResultReplaced)
        self.__commChannel.sigLiveResultUpdated.connect(self._onLiveResultUpdated)
        self.__commChannel.sigLivePatternLocalized.connect(self._onLivePatternLocalized)
        # A result another module made (ImControl's live reconstruction tool)
        # joins the reconstruction list like one of ImProcess's own.
        external = getattr(self.__moduleCommChannel, 'sigProcessingResultProduced', None)
        if external is not None:
            external.connect(self._onExternalResultProduced)
        # Files ImControl asks to be opened (its after-recording action).
        openRequests = getattr(self.__moduleCommChannel, 'sigOpenInImProcess', None)
        if openRequests is not None:
            openRequests.connect(self._onOpenInImProcess)

        # List of Controllers for the GUI Widgets
        self.__factory = ImProcessWidgetControllerFactory(
            self.__commChannel, self.__moduleCommChannel
        )

        self.mainViewController = self.__factory.createController(
            ImProcessMainViewController, self.__mainView
        )
        self.resultWindowManager = None
        if self.__imageDisplay == IMAGE_DISPLAY_WINDOWS:
            self._startWindowMode()
        self.imageToolbarController = ImageToolbarController(
            self.__commChannel,
            self.__mainView,
            self.mainViewController.reconstructionController,
        )
        self.viewerActions = None
        if self.__imageDisplay != IMAGE_DISPLAY_WINDOWS:
            try:
                from .viewer_actions_improcess import ImProcessViewerActions

                self.viewerActions = ImProcessViewerActions(
                    self.__mainView,
                    self.mainViewController.reconstructionController,
                    self.imageToolbarController,
                )
            except Exception:
                # Right-click actions are an extra; never keep ImProcess from starting.
                self.__logger.exception("Could not set up the viewer right-click actions")
        self.napariEndpointController = None
        try:
            from .NapariEndpointController import NapariEndpointController

            self.napariEndpointController = NapariEndpointController(
                self.__commChannel,
                self.__mainView,
                self.mainViewController.reconstructionController,
                processing_config=getattr(self, '_processingConfigLoaded', None),
            )
        except Exception:
            # Endpoints are an extra on top of the viewer; a broken npe2
            # environment must not keep ImProcess from starting.
            self.__logger.exception("Could not set up napari endpoints")
        self.fijiController = None
        try:
            from .FijiController import FijiController

            self.fijiController = FijiController(
                self.__commChannel,
                self.__mainView,
                self.mainViewController.reconstructionController,
            )
        except Exception:
            # Fiji is an optional extra; a broken setup there must not keep
            # ImProcess from starting.
            self.__logger.exception("Could not set up the Fiji link")
        self.workflowController = None
        try:
            from .WorkflowController import WorkflowController

            self.workflowController = WorkflowController(
                self.__commChannel,
                self.__mainView,
                self.mainViewController.reconstructionController,
                processing_config=getattr(self, '_processingConfigLoaded', None),
            )
            if self.napariEndpointController is not None:
                # An endpoint session's layers read a result's (lazy) data;
                # the workflow controller must not close a source under them.
                self.workflowController.addHolder(
                    self.napariEndpointController.heldResultUids,
                    changed=self.napariEndpointController.sigSessionsChanged,
                )
        except Exception:
            self.__logger.exception("Could not set up workflow export/run")
        self._resultProcessorControllers = {}
        self._consoleController = None
        self._sorterController = None
        # Runtime panels that publish their own results (multi-action producers
        # like Multicolor) expose sigResultProduced; we forward it to the comm
        # channel once. Tracks which panels have had that bridge connected.
        self._panelResultBridges = set()
        # Measurement panels re-measuring on every result change; tracked by
        # widget identity so reopening a dock cannot double-connect.
        self._resultFollowers = set()
        # ROI manager panels already given their shortcuts and autosave hook.
        self._roiManagerPanels = set()
        self._roiManagerWidgets = []

        # Configurable keyboard shortcuts (shared imcommon ShortcutManager,
        # Fiji-parity defaults, per-user JSON overrides). Never let shortcut
        # wiring block ImProcess startup.
        self._shortcutManager = None
        try:
            self._setup_shortcuts()
        except Exception:
            self.__logger.exception("Could not set up keyboard shortcuts")

        # Register the view's dock layout with the shared widget-state
        # persistence service so it is auto-restored at startup and auto-saved
        # at shutdown. Failures here must never block ImProcess from coming up.
        # (Both adapters were initialised to None at the top of __init__.)
        try:
            from imswitch.imcommon.model import getWidgetStatePersistence

            self.__guiLayoutStateAdapter = _GuiLayoutStateAdapter(
                self.__mainView, main_controller=self,
            )
            persistence = getWidgetStatePersistence()
            persistence.register(_GUI_LAYOUT_STATE_KEY, self.__guiLayoutStateAdapter)
            # Owned here, not by the panel: the ROI manager is runtime-loaded
            # and is usually absent when startup state is restored, so a
            # widget-registered adapter would silently drop the saved sets
            # (A-09).
            self.__roiManagerStateAdapter = _ROIManagerStateAdapter(
                self.__mainView, logger=self.__logger,
            )
            persistence.register(
                _ROI_MANAGER_STATE_KEY, self.__roiManagerStateAdapter
            )
            try:
                persistence.loadWidgetState(_GUI_LAYOUT_STATE_KEY, 'default')
            except Exception as e:
                self.__logger.warning(
                    f'Failed to restore ImProcess dock layout: {e}'
                )
            try:
                persistence.loadWidgetState(_ROI_MANAGER_STATE_KEY, 'default')
            except Exception as e:
                self.__logger.warning(f'Failed to restore ImProcess ROI sets: {e}')
        except Exception as e:
            self.__logger.debug(
                f'Widget-state persistence unavailable for ImProcess layout: {e}'
            )

        # Wire producing panels unconditionally: on a fresh profile there is
        # no saved layout, so the persistence adapter hook above never fires,
        # and startup-constructed panels (projection, segmentation, PSF,
        # colocalization) would otherwise never get their
        # ResultProcessorController. Wiring is idempotent, so a later layout
        # restore re-running it is harmless.
        self._wire_runtime_result_processors()

    def _initialize_plugins(self):
        """
        Initialize the plugin registry based on config or standalone defaults.
        
        Order of precedence:
        1. If setup.json has a "processing" block, load specified plugins
        2. Otherwise, load standalone defaults (view-only + universal processors)
        """
        from imswitch.improcess.reconstructors.registry import get_registry
        from imswitch.improcess.reconstructors import (
            _all_reconstructor_classes, register_default_reconstructors,
        )
        from imswitch.improcess.processors import (
            _all_processor_classes, register_default_processors,
        )
        from imswitch.improcess.plugins import load_user_plugins

        registry = get_registry()
        registry.clear()

        # Discover user drop-in analysis plugins first, so they are available to
        # register_default_processors / register_default_reconstructors and
        # every enumeration below. Tolerant: a broken plugin is logged and
        # skipped, never blocking startup.
        loaded = load_user_plugins()
        if loaded.ids:
            self.__logger.info(
                f"Discovered {len(loaded.ids)} user analysis plugin(s): "
                f"processors={loaded.processors}, "
                f"reconstructors={loaded.reconstructors}, "
                f"analysis_tools={loaded.analysis_tools}"
            )
        for error in loaded.errors:
            self.__logger.warning(
                f"Skipped analysis plugin {error.path}: {error.message.splitlines()[-1]}"
            )

        # Check if we have a setup configuration.
        #
        # The `processing` block is an ImProcess-specific addition. It is not a
        # typed field on SetupInfo, so it lands in `_catchAll` (because the
        # dataclass uses `@dataclass_json(undefined=Undefined.INCLUDE)`).
        processing_config = self.__processingConfig
        if processing_config is None:
            processing_config = load_processing_config(self.__logger)
        # Kept for controllers built later that read their own keys from the
        # same block (napari endpoints).
        self._processingConfigLoaded = dict(processing_config or {})

        reconstructor_ids, processor_ids, has_plugin_config = plugin_ids_from_config(
            processing_config
        )
        if has_plugin_config:
            # Config-driven mode
            self.__logger.info(
                f"Loading plugins from config: reconstructors={reconstructor_ids}, "
                f"processors={processor_ids}"
            )
        else:
            # Standalone defaults
            self.__logger.info("Using standalone defaults: view-only + drift-correct")
        
        # A setup may name an id this computer does not have (a drop-in plugin
        # that lives on another computer, a typo, a plugin from a newer
        # ImSwitch). That must not stop ImProcess from starting: skip it, say
        # so, and register the rest. The register_* functions stay strict.
        configured_reconstructors = reconstructor_ids
        reconstructor_ids = self._known_plugin_ids(
            "reconstructors", reconstructor_ids, _all_reconstructor_classes()
        )
        processor_ids = self._known_plugin_ids(
            "processors", processor_ids, _all_processor_classes()
        )
        if configured_reconstructors and not reconstructor_ids:
            reconstructor_ids = plugin_ids_from_config({})[0]
            self.__logger.warning(
                f"None of the configured reconstructors is available on this "
                f"computer; registering the default {reconstructor_ids} instead."
            )

        # Register only the plugins requested by config / standalone defaults.
        register_default_reconstructors(registry, reconstructor_ids)
        register_default_processors(registry, processor_ids)
        
        self.__logger.info(
            f"Plugin registry initialized: "
            f"{len(registry.reconstructors())} reconstructors, "
            f"{len(registry.processors())} processors"
        )

    def _known_plugin_ids(self, key: str, ids, available: Mapping) -> list[str]:
        """``ids`` without the ones ``available`` does not have, one warning each.

        ``key`` is the ``processing`` key the list came from, named in the
        warning so the setup file can be fixed.
        """
        if not isinstance(ids, list):
            self.__logger.warning(
                f"processing.{key} must be a list of plugin ids, not "
                f"{type(ids).__name__}; ignoring it."
            )
            return []
        known: list[str] = []
        for plugin_id in ids:
            if isinstance(plugin_id, str) and plugin_id in available:
                known.append(plugin_id)
            else:
                self.__logger.warning(
                    f"processing.{key} names {plugin_id!r}, which this computer does "
                    f"not have; skipping it. Available: {sorted(available)}"
                )
        return known

    def _register_startup_runtime_processors(self) -> None:
        """Register processors required by config-enabled runtime panels."""
        from imswitch.improcess.model.runtime_tools import runtime_analysis_tool_specs
        from imswitch.improcess.reconstructors.registry import get_registry
        from imswitch.improcess.processors import register_processor_by_id

        registry = get_registry()
        specs = runtime_analysis_tool_specs()
        for tool_id in self.__mainView.startupRuntimeAnalysisToolIds():
            spec = specs.get(tool_id)
            if spec is None or spec.processor_id is None:
                continue
            if (
                registry.get_processor(spec.processor_id, raise_on_missing=False)
                is not None
            ):
                continue
            try:
                plugin = register_processor_by_id(registry, spec.processor_id)
            except Exception:
                self.__logger.exception(
                    f"Failed to register startup analysis processor "
                    f"{spec.processor_id!r} for panel {tool_id!r}"
                )
                continue
            self.__logger.info(
                f"Registered startup analysis processor: "
                f"{plugin.id} ({plugin.name})"
            )

    def _setup_shortcuts(self) -> None:
        """Wire configurable keyboard shortcuts (same machinery as imcontrol)."""
        from imswitch.imcommon.controller.ShortcutManager import ShortcutManager
        from imswitch.improcess.controller.shortcuts import (
            load_shortcut_overrides,
            register_improcess_shortcuts,
        )

        if not hasattr(self.__mainView, 'shortcutsMenu'):
            return
        self._shortcutManager = ShortcutManager()
        register_improcess_shortcuts(self._shortcutManager, self.__mainView)
        self._shortcutManager.loadConfigOverrides(load_shortcut_overrides())
        self._shortcutManager.computeEffectiveBindings()
        self._shortcutManager.build(self.__mainView.shortcutsMenu, self.__mainView)
        self.__mainView.updateActionShortcutDisplays(
            self._shortcutManager.getEffectiveBindings()
        )
        self.__mainView.sigConfigureShortcuts.connect(self._openShortcutEditor)
        # Only the visible module tab's shortcut set may be live: all tabs
        # share one top-level window, so a hidden module's Window-scoped
        # bindings would otherwise stay active and collide with ours.
        if hasattr(self.__mainView, 'sigModuleVisibilityChanged'):
            self.__mainView.sigModuleVisibilityChanged.connect(
                self._shortcutManager.setBindingsEnabled
            )
            self._shortcutManager.setBindingsEnabled(self.__mainView.isVisible())

    def _openShortcutEditor(self) -> None:
        from imswitch.imcommon.view.ShortcutEditorDialog import ShortcutEditorDialog
        from imswitch.improcess.controller.shortcuts import save_shortcut_overrides

        if self._shortcutManager is None:
            return
        kwargs = {}
        registry = getattr(getattr(self, 'viewerActions', None), 'registry', None)
        if registry is not None:
            import inspect

            try:
                accepts = 'viewerActionRegistry' in inspect.signature(
                    ShortcutEditorDialog.__init__).parameters
            except (TypeError, ValueError):
                accepts = False
            if accepts:
                kwargs['viewerActionRegistry'] = registry
        dialog = ShortcutEditorDialog(
            self.__mainView,
            self._shortcutManager,
            persistCallback=save_shortcut_overrides,
            **kwargs,
        )
        dialog.exec_()
        self.__mainView.updateActionShortcutDisplays(
            self._shortcutManager.getEffectiveBindings()
        )
        self._showROIShortcutKeys()

    def _refresh_runtime_processor_choices(self):
        from imswitch.improcess.model.runtime_tools import (
            runtime_analysis_tool_specs,
            sorted_tool_specs,
        )
        from imswitch.improcess.view.tool_menu import ToolMenuEntry

        def menu_entries(tool_specs):
            entries = []
            seen_widgets = set()
            for spec in sorted_tool_specs(tool_specs.values()):
                # Collapse tools that share one widget into a single entry: the
                # multicolor registration + apply processors both open the
                # Multicolor panel, so without this they show up twice. First
                # (sorted) id wins.
                if spec.attribute in seen_widgets:
                    continue
                seen_widgets.add(spec.attribute)
                # Every tool is listed; an open one is ticked, and picking it
                # raises its panel (ensureRuntimeAnalysisWidget shows an
                # existing dock instead of building another).
                entries.append(ToolMenuEntry(
                    id=spec.id,
                    title=spec.title,
                    category=spec.category,
                    description=spec.description,
                    open=bool(self.__mainView.isRuntimeAnalysisToolLoaded(spec.id)),
                ))
            return entries

        # Origin-split menus: built-in tools behind the Tools toolbar button,
        # drop-in plugins behind the Plugins one. This method is the single
        # refresh path for both (startup wiring and the plugin-reload handler
        # call it).
        self.__mainView.setAvailableRuntimeProcessors(
            menu_entries(runtime_analysis_tool_specs(origin="builtin"))
        )
        if hasattr(self.__mainView, 'setAvailablePluginTools'):
            self.__mainView.setAvailablePluginTools(
                menu_entries(runtime_analysis_tool_specs(origin="user")),
                placeholder='No plugins installed',
            )

    def _restore_runtime_processor(self, processor_id: str) -> None:
        """Re-register a processor that was runtime-loaded last session.

        Called from the persistence adapter before the view recreates the
        matching widget dock. Unknown ids and processor-less tools are skipped
        silently — the widget restore handles
        them on the view side.
        """
        from imswitch.improcess.model.runtime_tools import runtime_analysis_tool_specs
        from imswitch.improcess.reconstructors.registry import get_registry
        from imswitch.improcess.processors import register_processor_by_id

        spec = runtime_analysis_tool_specs().get(processor_id)
        if spec is None or spec.processor_id is None:
            return
        registry = get_registry()
        if (
            registry.get_processor(spec.processor_id, raise_on_missing=False)
            is not None
        ):
            return
        try:
            plugin = register_processor_by_id(registry, spec.processor_id)
        except Exception:
            self.__logger.exception(
                f"Failed to restore runtime processor {processor_id!r} from "
                f"persisted layout state"
            )
            return
        self.__logger.info(
            f"Restored runtime-loaded processor: {plugin.id} ({plugin.name})"
        )

    def _load_runtime_processor(self, processor_id: str):
        from imswitch.improcess.model.runtime_tools import runtime_analysis_tool_specs
        from imswitch.improcess.reconstructors.registry import get_registry
        from imswitch.improcess.processors import register_processor_by_id

        spec = runtime_analysis_tool_specs().get(processor_id)
        if spec is None:
            self.__logger.warning(f"Unknown runtime analysis tool: {processor_id}")
            self._refresh_runtime_processor_choices()
            return
        registry = get_registry()
        is_processor = spec.processor_id is not None
        plugin = (
            registry.get_processor(spec.processor_id, raise_on_missing=False)
            if is_processor
            else None
        )
        if plugin is not None:
            self.__logger.info(f"Processor already loaded: {spec.processor_id}")
        elif is_processor:
            # Wrap register_processor_by_id: a processor whose import or
            # __init__ raises must not crash the load handler — log the
            # traceback so the user can see *why* nothing showed up.
            try:
                plugin = register_processor_by_id(registry, spec.processor_id)
                self.__logger.info(
                    f"Runtime-loaded processor: {plugin.id} ({plugin.name})"
                )
            except Exception:
                self.__logger.exception(
                    f"Failed to register processor {spec.processor_id!r}"
                )
                self._refresh_runtime_processor_choices()
                return
        dock_title = self.__mainView.ensureRuntimeAnalysisWidget(processor_id)
        if dock_title is not None:
            self.__logger.info(f"Runtime-opened analysis tool: {dock_title}")
            self._wire_runtime_result_processor(processor_id)
        self._refresh_runtime_processor_choices()

    def _reload_user_plugins(self) -> None:
        """Re-scan the drop-in plugins folder; refresh the tool list and the
        reconstructor picker.

        Newly added plugins appear in the 'Load plugin' combo (processors) and
        in the Parameters-dock picker (reconstructors); removed ones drop out.
        Re-registering with fresh instances means an edited processor's new
        code is used the next time its panel is opened (an already-open panel
        keeps the instance it was built with until closed and reopened). An
        edited reconstructor is swapped in at once, its parameter widget
        rebuilt, unless a reconstruction is running -- then the reconstructors
        are left alone, so a job never straddles two versions of one plugin.
        """
        from imswitch.improcess.reconstructors.registry import get_registry
        from imswitch.improcess.processors import register_processor_by_id
        from imswitch.improcess.plugins import load_user_plugins

        loaded = load_user_plugins()
        self.__logger.info(
            f"Reloaded drop-in analysis plugins: processors={loaded.processors}, "
            f"reconstructors={loaded.reconstructors}, "
            f"analysis_tools={loaded.analysis_tools}"
        )
        for error in loaded.errors:
            self.__logger.warning(
                f"Skipped analysis plugin {error.path}: "
                f"{error.message.splitlines()[-1]}"
            )

        registry = get_registry()
        for processor_id in loaded.processors:
            try:
                register_processor_by_id(registry, processor_id)
            except Exception:
                self.__logger.exception(
                    f"Failed to (re)register plugin processor {processor_id!r}"
                )

        self._reload_user_reconstructors(registry, loaded.reconstructors)
        self._refresh_runtime_processor_choices()
        self._refresh_reconstructor_choices()

    def _refresh_reconstructor_choices(self) -> None:
        """Offer every known-but-unregistered reconstructor in Tools -> Load
        reconstructor: the built-ins the setup file did not name, plus any
        drop-in that is discovered but not registered."""
        from imswitch.improcess.reconstructors import available_reconstructor_specs
        from imswitch.improcess.reconstructors.registry import get_registry

        setter = getattr(self.__mainView, 'setAvailableReconstructors', None)
        if not callable(setter):
            return
        loaded = {plugin.id for plugin in get_registry().reconstructors()}
        setter(
            [
                (plugin_id, name, description)
                for plugin_id, name, description in available_reconstructor_specs()
                if plugin_id not in loaded
            ]
        )

    def _load_runtime_reconstructor(self, plugin_id: str) -> None:
        """Register a reconstructor for this session and make it active.

        The counterpart of the processors' *Load tool* combo: a built-in the
        setup file did not name (or a drop-in that is discovered but not
        registered) is instantiated, offered in the Parameters-dock picker and
        selected. Nothing is written to the setup file; to keep it across
        sessions, add it to ``processing.reconstructors`` there.
        """
        from imswitch.improcess.reconstructors import register_reconstructor_by_id
        from imswitch.improcess.reconstructors.registry import get_registry

        registry = get_registry()
        plugin = registry.get_reconstructor(plugin_id, raise_on_missing=False)
        if plugin is None:
            try:
                plugin = register_reconstructor_by_id(registry, plugin_id)
            except Exception:
                self.__logger.exception(f"Failed to load reconstructor {plugin_id!r}")
                self._show_status_message(
                    f"Could not load reconstructor {plugin_id!r}; see the log for why"
                )
                self._refresh_reconstructor_choices()
                return
            self.__logger.info(
                f"Runtime-loaded reconstructor: {plugin.id} ({plugin.name})"
            )
        else:
            self.__logger.info(f"Reconstructor already loaded: {plugin_id}")

        manager = getattr(
            getattr(self, 'mainViewController', None), 'reconstructorManager', None
        )
        activated = (
            bool(manager.reconstructorLoaded(plugin_id)) if manager is not None else False
        )
        if activated:
            self._show_status_message(
                f"Loaded {plugin.name}; it is now the active reconstructor"
            )
        else:
            self._show_status_message(
                f"Loaded {plugin.name}; select it in the Parameters dock once a "
                "file it accepts is open"
            )
        self._refresh_reconstructor_choices()

    def _reload_user_reconstructors(self, registry, loaded_ids) -> bool:
        """Bring the registry's drop-in reconstructors in line with the folder.

        Removed plugins are unregistered (the picker reads the registry, so a
        stale entry would stay on offer), edited ones are re-registered with
        a fresh instance, and unchanged ones keep the instance they have --
        the version stamp is a digest of the file, so "unchanged" is exact
        and an untouched plugin's parameter widget survives a reload. The
        reconstructor manager then re-syncs the active reconstructor and the
        picker.

        Refused, with nothing touched, while a reconstruction is running: the
        job holds the instance it started with, and swapping the registry
        underneath it would leave the job, the picker and the active
        reconstructor on different versions of one plugin. Returns whether
        the reload happened.
        """
        from imswitch.improcess.model.plugin_versions import plugin_version
        from imswitch.improcess.reconstructors import (
            builtin_reconstructor_ids,
            register_reconstructor_by_id,
        )

        if self._reconstruction_in_progress():
            message = (
                "A reconstruction is running; drop-in reconstructors were not "
                "reloaded. Reload plugins again when it has finished."
            )
            self.__logger.warning(message)
            self._show_status_message(message)
            return False

        builtin = set(builtin_reconstructor_ids())
        wanted = set(loaded_ids)
        for plugin in list(registry.reconstructors()):
            if plugin.id not in builtin and plugin.id not in wanted:
                registry.unregister_reconstructor(plugin.id)
                self.__logger.info(
                    f"Unregistered removed plugin reconstructor {plugin.id!r}"
                )
        for plugin_id in loaded_ids:
            current = registry.get_reconstructor(plugin_id, raise_on_missing=False)
            if (
                current is not None
                and plugin_version(current) == getattr(current, 'version', None)
            ):
                # Same file bytes as when it was registered: nothing to swap.
                continue
            try:
                register_reconstructor_by_id(registry, plugin_id)
                self.__logger.info(
                    f"(Re)registered plugin reconstructor {plugin_id!r}"
                )
            except Exception:
                self.__logger.exception(
                    f"Failed to (re)register plugin reconstructor {plugin_id!r}"
                )

        manager = getattr(
            getattr(self, 'mainViewController', None), 'reconstructorManager', None
        )
        if manager is not None:
            manager.pluginsReloaded()
        return True

    def _reconstruction_in_progress(self) -> bool:
        """Whether a reconstruction job or a live reconstruction is running."""
        main_view_controller = getattr(self, 'mainViewController', None)
        checks = (
            getattr(
                getattr(main_view_controller, 'reconstructorManager', None),
                'isReconstructionRunning',
                None,
            ),
            getattr(
                getattr(main_view_controller, 'liveModeController', None),
                'isLiveReconstructionRunning',
                None,
            ),
        )
        return any(callable(check) and bool(check()) for check in checks)

    def _show_status_message(self, message: str) -> None:
        show = getattr(self.__mainView, 'showStatusMessage', None)
        if callable(show):
            try:
                show(message)
            except Exception:
                pass

    def _wire_runtime_result_processor(self, processor_id: str) -> None:
        widget = self.__mainView.getRuntimeAnalysisWidget(processor_id)
        if widget is None:
            return
        # A standalone AnalysisTool may expose arbitrary custom signals,
        # including one called sigRunRequested. Never interpret that as the
        # result-processor contract: only provide optional result following.
        from imswitch.improcess.model.runtime_tools import runtime_analysis_tool_specs

        spec = runtime_analysis_tool_specs().get(processor_id)
        if spec is not None and spec.widget_kind == "analysis-tool":
            self._wire_result_follower(widget)
            return
        if processor_id == "roi-manager":
            # The panel exists now; hand it the state that was restored before
            # it did (A-09). Idempotent — the stash is cleared once applied.
            adapter = getattr(self, '_ImProcessMainController__roiManagerStateAdapter', None)
            if adapter is not None:
                adapter.applyStashTo(widget)
            self._wire_roi_manager_panel(widget)
        if processor_id == "graph":
            if self.mainViewController.graphController is None:
                self.mainViewController.graphController = self.__factory.createController(
                    GraphController,
                    widget,
                )
            # The panel is usually opened after a result is already selected,
            # and GraphController only renders on future selection changes —
            # seed it so the graph is populated the moment it appears.
            self._seed_graph_controller()
            return
        if processor_id == "console":
            if self._consoleController is None or self._consoleController._widget is not widget:
                self._consoleController = self.__factory.createController(
                    PythonConsoleController, widget
                )
                widget.sigSendToPythonStep.connect(self._sendCodeToPythonStep)
            # Like Graph: usually opened after a result is chosen, and the
            # controller only hears future changes, so say which one is current.
            try:
                current = self.mainViewController.reconstructionController.getActiveResult()
            except Exception:
                current = None
            self._consoleController.seed(current)
            return
        if processor_id == "sorter":
            if self._sorterController is None or self._sorterController._widget is not widget:
                from .SorterController import SorterController

                reconWidget = getattr(self.__mainView, 'reconstructionWidget', None)
                self._sorterController = self.__factory.createController(
                    SorterController,
                    widget,
                    reconstructionController=self.mainViewController.reconstructionController,
                    keyScope=[reconWidget],
                    sessionController=lambda: getattr(
                        self.mainViewController, 'processingSessionController', None
                    ),
                )
            return
        if processor_id == "metadata":
            if self.mainViewController.metadataController is None:
                from .MetadataController import MetadataController

                self.mainViewController.metadataController = (
                    self.__factory.createController(MetadataController, widget)
                )
            # Like Graph, the panel is usually opened after a file is already
            # loaded, and the controller only sees *future* data changes —
            # seed it so the metadata is there the moment the dock appears.
            self._seed_metadata_controller()
            return
        # Single-processor panels (generic ResultProcessorWidget, and custom
        # panels like Segmentation that conform to the contract) run one
        # processor and publish through ResultProcessorController.
        if hasattr(widget, "sigRunRequested"):
            if processor_id not in self._resultProcessorControllers:
                self._resultProcessorControllers[processor_id] = self.__factory.createController(
                    ResultProcessorController,
                    widget,
                )
            self._seed_runtime_result_processor(widget)
            return
        # Multi-action producing panels (e.g. Multicolor: register + apply)
        # publish their own results via sigResultProduced; forward those to the
        # reconstruction list and feed them the current result.
        if hasattr(widget, "sigResultProduced"):
            self._wire_producing_panel(widget)
            return
        # Measurement panels (Profile, ROI stats, ROI manager) neither run a
        # processor nor publish results, so neither branch above reaches them
        # — and they read their pixels from the viewer, which switching
        # reconstruction silently changes underneath them.
        self._wire_result_follower(widget)

    def _sendCodeToPythonStep(self, code: str) -> None:
        """Open the Python step's panel with ``code`` in its editor (the console's button).

        Nothing runs: the step is the recorded, replayable form of the code, and
        the person sending it chooses the inputs and the output ports.
        """
        self._load_runtime_processor("python")
        panel = self.__mainView.getRuntimeAnalysisWidget("python")
        setter = getattr(panel, "setParameterValues", None)
        if not callable(setter) or not setter({"code": code}):
            self._show_status_message("Could not open the Python step.")
            return
        note = "Sent from the console; nothing has run yet."
        if "publish(" in code:
            note += " A step returns its results in outputs = {...} instead of publish(...)."
        panel.setStatusText(note)
        self._show_status_message("Code sent to the Python step.")

    def _wire_roi_manager_panel(self, widget) -> None:
        """Undo/redo shortcuts and crash-recovery autosave for the ROI panel.

        Both are wired when the panel is built, not at startup: it is
        runtime-loaded, so binding earlier would bind to nothing.
        """
        if id(widget) in self._roiManagerPanels:
            return
        self._roiManagerPanels.add(id(widget))

        if self._shortcutManager is not None:
            try:
                from .shortcuts import register_roi_manager_shortcuts

                register_roi_manager_shortcuts(
                    self._shortcutManager, widget, owner=self.__mainView
                )
                self._roiManagerWidgets.append(weakref.ref(widget))
                self._showROIShortcutKeys()
            except Exception:
                self.__logger.debug(
                    "Could not register ROI manager shortcuts", exc_info=True
                )

        signal = getattr(widget, "sigStateChanged", None)
        if signal is not None:
            signal.connect(self._autosaveROIState)

    def _showROIShortcutKeys(self) -> None:
        """Put the current ROI keys into the open ROI panels' tooltips."""
        if self._shortcutManager is None:
            return
        # Actions registered after the first computation have no effective
        # binding until it is run again.
        self._shortcutManager.computeEffectiveBindings()
        bindings = self._shortcutManager.getEffectiveBindings()
        alive = []
        for reference in self._roiManagerWidgets:
            panel = reference()
            if panel is not None:
                panel.setShortcutKeys(bindings)
                alive.append(reference)
        self._roiManagerWidgets = alive

    def _autosaveROIState(self) -> None:
        """Persist the ROI sets between shutdowns, so a crash costs seconds.

        Straight into the existing state store — the same place shutdown
        writes — rather than a recovery file of its own, so there is one
        payload and no question of which is newer (C-13/A-25).
        """
        try:
            from imswitch.imcommon.model import getWidgetStatePersistence

            getWidgetStatePersistence().saveWidgetState(
                _ROI_MANAGER_STATE_KEY, 'default'
            )
        except Exception:
            self.__logger.debug('Could not autosave ROI sets', exc_info=True)

    def _wire_result_follower(self, widget) -> None:
        """Have a panel recompute when the selected result changes.

        A measurement panel that keeps showing numbers from the previous
        reconstruction is worse than one showing none: nothing on screen says
        which result the values belong to.
        """
        setter = getattr(type(widget), "setCurrentResult", None)
        if not callable(setter) or id(widget) in self._resultFollowers:
            return
        self.__commChannel.sigCurrentResultChanged.connect(widget.setCurrentResult)
        # A follower that can list results must also hear about the *set*
        # changing, not only the selection (C-11): loading a reconstruction
        # while the panel is open would otherwise leave its picker showing the
        # results that existed when it was opened.
        available = getattr(type(widget), "setAvailableResults", None)
        if callable(available):
            self.__commChannel.sigResultsChanged.connect(
                lambda w=widget: self._seed_runtime_result_processor(w)
            )
        self._resultFollowers.add(id(widget))
        self._seed_runtime_result_processor(widget)

    def _seed_graph_controller(self) -> None:
        """Render the active result's plot payloads into a freshly opened Graph."""
        controller = self.mainViewController.graphController
        if controller is None:
            return
        try:
            result = self.mainViewController.reconstructionController.getActiveResult()
        except Exception:
            return
        try:
            controller.currentResultChanged(result)
        except Exception:
            self.__logger.debug(
                "Could not seed the Graph panel with the current result",
                exc_info=True,
            )

    def _seed_metadata_controller(self) -> None:
        """Show the already-loaded file's metadata in a freshly opened panel."""
        controller = self.mainViewController.metadataController
        if controller is None:
            return
        data_obj = getattr(self.mainViewController, '_currentDataObj', None)
        if data_obj is None:
            return
        try:
            controller.currentDataChanged(data_obj)
        except Exception:
            self.__logger.debug(
                "Could not seed the Metadata panel with the current data",
                exc_info=True,
            )

    def _wire_producing_panel(self, widget) -> None:
        """Bridge a panel that publishes its own results into the pipeline.

        Keyed by widget identity, not tool id: several tool ids can map to one
        panel (multicolor-registration and multicolor-apply share the
        Multicolor widget), and a per-id key would double-connect the forward,
        publishing every result twice.
        """
        comm_channel = self.__commChannel
        if id(widget) not in self._panelResultBridges:
            def _forward(result, name):
                comm_channel.sigResultProduced.emit(result, name)
                comm_channel.sigCurrentResultChanged.emit(result)

            widget.sigResultProduced.connect(_forward)
            self._panelResultBridges.add(id(widget))
        # Publishing and following are not alternatives. The ROI manager does
        # both — it produces a label image *and* measures whatever result is
        # selected — and routing it here used to cost it the follower wiring
        # entirely, so its across-results list went stale the moment it gained
        # a publish path. `_wire_result_follower` is idempotent.
        self._wire_result_follower(widget)

    def _seed_runtime_result_processor(self, widget) -> None:
        """Populate a newly opened processor dock with the loaded results.

        Runtime result-processor widgets are often opened after a
        reconstruction has already been selected. Those widgets only receive
        future sigCurrentResultChanged / sigResultsChanged events, so seed
        them explicitly at wire time — a multi-input panel opened after the
        reconstructions were loaded would otherwise show an empty picker.
        """
        # Looked up on the class: a Qt widget that does not define the method
        # answers a plain instance getattr by raising, not by returning None.
        available = getattr(type(widget), "setAvailableResults", None)
        if callable(available):
            available = available.__get__(widget)
            try:
                available(
                    self.__commChannel.getAllResults(),
                    self.__commChannel.getSelectedResults(),
                )
            except Exception:
                self.__logger.debug(
                    "Could not seed runtime processor widget with the result set",
                    exc_info=True,
                )
        setter = getattr(widget, "setCurrentResult", None)
        if not callable(setter):
            return
        try:
            result = self.mainViewController.reconstructionController.getActiveResult()
        except Exception:
            return
        try:
            setter(result)
        except Exception:
            self.__logger.debug(
                "Could not seed runtime processor widget with current result",
                exc_info=True,
            )

    def _wire_runtime_result_processors(self) -> None:
        from imswitch.improcess.model.runtime_tools import runtime_analysis_tool_specs

        for tool_id in runtime_analysis_tool_specs().keys():
            self._wire_runtime_result_processor(tool_id)

    def _onResultProduced(self, result, name):
        """Bridge processing result to imcontrol if display is enabled."""
        self._routeResultToAnalysisPanels(result)
        self._bridgeResultToImcontrol(result, name)

    def _onResultReplaced(self, _old, new, name):
        """A result refined in place is, to the panels, a produced one."""
        self._onResultProduced(new, name)

    def _routeResultToAnalysisPanels(self, result) -> None:
        """Show non-image results in the panels that can actually render them.

        Table- and curve-kind results carry nothing the reconstruction viewer
        can draw, so producing one used to leave the user staring at a cleared
        canvas. Route their rows to the shared Results dock and reveal the
        Graph dock for curves, gated on ``kind`` so ordinary image results
        (many of which also expose plot payloads) never steal focus.

        The two are not exclusive. An analysis that fits something produces
        both a curve and the parameters of the fit; a result may therefore
        render into the Graph *and* contribute rows, and one that says so via
        ``publishes_table_rows`` gets both. Rows stay opt-in outside
        ``kind == "table"`` because a localization result's ``table_records()``
        can run to six figures.
        """
        from imswitch.improcess.model.result import result_kind

        kind = result_kind(result)
        if kind == "table" or getattr(result, "publishes_table_rows", False):
            self._appendResultTableRecords(result)
        if kind == "curve" and self._resultHasPlotPayloads(result):
            try:
                if not self.__mainView.raiseDockByTitle('Graph'):
                    # The Graph is a runtime panel and is not there until it is
                    # opened (``graphPanel`` is off by default): a curve made
                    # before that would be drawn nowhere. Ask for the panel the
                    # way a pushed plot does, then bring it forward.
                    self.__mainView.sigLoadProcessorRequested.emit('graph')
                    self.__mainView.raiseDockByTitle('Graph')
            except Exception:
                self.__logger.debug(
                    "Could not reveal the Graph dock", exc_info=True
                )

    def _appendResultTableRecords(self, result) -> None:
        try:
            records = list(result.table_records())
            if not records:
                return
            columns = list(result.table_columns()) or list(records[0].keys())
        except Exception:
            self.__logger.exception(
                "Could not read table records from %s",
                getattr(result, "name", type(result).__name__),
            )
            return
        try:
            self.__mainView.appendResultTableRecords(columns, records)
        except Exception:
            self.__logger.exception("Could not append result rows to the Results table")

    @staticmethod
    def _resultHasPlotPayloads(result) -> bool:
        payloads = getattr(result, "plot_payloads", None)
        if not callable(payloads):
            return False
        try:
            return bool(payloads())
        except Exception:
            return False

    def _onOpenInImProcess(self, paths):
        """Open the files ImControl announced, as File > Quick load data does.

        A failure is said in the status bar and the log, never raised into the
        signal that carried the request.
        """
        paths = [str(path) for path in (paths or ())]
        if not paths:
            return
        try:
            self.mainViewController.fileIOController.quickLoadPaths(paths)
        except Exception as error:
            self.__logger.error(f'Could not open {paths} sent by ImControl', exc_info=True)
            self.__commChannel.sigStatusMessage.emit(
                f'Could not open {len(paths)} file(s) sent by ImControl: {error}')
            return
        self.__commChannel.sigStatusMessage.emit(
            f'Opened {len(paths)} file(s) sent by ImControl')

    def _onExternalResultProduced(self, result, name):
        """Fold a result produced by another module into the reconstruction list.

        ImControl's live reconstruction tool sends the result it holds. It
        arrives as an object, exactly as a panel's result does, so it is
        published the same way: listed, made current, and bridged back to
        the ImControl viewer when that display is on.
        """
        if result is None:
            return
        name = str(name or getattr(result, 'name', '') or 'result')
        self.__commChannel.sigResultProduced.emit(result, name)
        self.__commChannel.sigCurrentResultChanged.emit(result)
        self.__commChannel.sigStatusMessage.emit(f'Received "{name}" from ImControl')

    def _onLivePatternLocalized(self, pattern):
        """Say which grid a live MoNaLISA run localized, in the status bar and the log."""
        try:
            text = (
                f"Live MoNaLISA: pattern localized on the first stack: period "
                f"{float(pattern['row_period']):.2f} x {float(pattern['col_period']):.2f} px, "
                f"offset {float(pattern['row_offset']):.2f} / "
                f"{float(pattern['col_offset']):.2f} px (row / col)"
            )
        except (KeyError, TypeError, ValueError):
            return
        self.__logger.info(text)
        self.__commChannel.sigStatusMessage.emit(text)

    def _onLiveResultUpdated(self, result):
        """Bridge live result update to imcontrol if display is enabled."""
        self._bridgeResultToImcontrol(result, result.name if hasattr(result, 'name') else 'Live Result')

    def _bridgeResultToImcontrol(self, result, name):
        """Extract displayable image and emit to imcontrol viewer if configured."""
        config = self.__processingConfig
        if isinstance(config, Mapping):
            enabled = is_live_display_in_imcontrol_enabled(config)
        else:
            enabled = self._processingConfigValue('live_display_in_imcontrol', False)
        if not enabled:
            return

        if not self.__moduleCommChannel.isModuleRegistered('imcontrol'):
            return

        if not hasattr(result, 'data'):
            return

        image = self._displayImageForImcontrol(result)
        if image is None:
            return

        scale = None
        if hasattr(result, 'axis_scales') and result.axis_scales:
            scale = result.axis_scales[-2:] if len(result.axis_scales) >= 2 else None
        if scale is not None:
            # The ImControl viewer is in micrometres; a MoNaLISA result is in
            # nanometres, and sending its scale unchanged drew it a thousand
            # times too large.
            from imswitch.imcommon.model.ome_metadata import micrometres_per_unit
            factor = micrometres_per_unit(getattr(result, 'scale_unit', ''))
            if factor is not None:
                scale = [float(value) * factor for value in scale]

        self.__moduleCommChannel.sigLiveReconResult.emit(name, image, scale)

    def _processingConfigValue(self, key: str, default: Any = None) -> Any:
        """Read an ImProcess config value from dict-like or setup-like config."""
        config = self.__processingConfig
        if config is None:
            return default

        if isinstance(config, Mapping):
            return config.get(key, default)

        if hasattr(config, key):
            return getattr(config, key)

        catch_all = getattr(config, "_catchAll", None)
        if isinstance(catch_all, Mapping):
            processing = catch_all.get("processing", {}) or {}
            if isinstance(processing, Mapping):
                return processing.get(key, default)

        return default

    @staticmethod
    def _displayImageForImcontrol(result):
        """Return a 2D image slice suitable for ImageWidget.addStaticLayer."""
        data = np.asarray(result.data)
        if data.ndim < 2:
            return None
        if data.ndim == 2:
            return data

        axis_labels = list(getattr(result, 'axis_labels', []) or [])
        indices = []
        for axis in range(data.ndim - 2):
            label = str(axis_labels[axis]).lower() if axis < len(axis_labels) else ""
            if label in {"t", "time", "timepoint", "timepoints"} or "time" in label:
                indices.append(max(0, data.shape[axis] - 1))
            else:
                indices.append(data.shape[axis] // 2)
        return data[tuple(indices)]

    def _startWindowMode(self) -> None:
        """Show results in one window each; the image toolbar acts on the active one."""
        from imswitch.improcess.view.result_windows import ResultWindowManager

        manager = ResultWindowManager(
            self.__mainView, statusMessage=self.__commChannel.sigStatusMessage.emit
        )
        self.resultWindowManager = manager
        self.mainViewController.reconstructionController.setWindowManager(manager)
        manager.setWindowMenu(self.__mainView.windowMenu)
        # The ROI Manager, ROI stats and Profile follow the active window.
        if hasattr(self.__mainView, 'bindWindowManager'):
            self.__mainView.bindWindowManager(manager)
        # ImProcessMainView is a tab page, so Qt never delivers it a closeEvent
        # and sigClosing is not emitted on the real shutdown path; closeEvent()
        # below (called directly by the module shutdown) closes the windows.
        # The connection stays for a view that is closed as a window.
        self.__mainView.sigClosing.connect(manager.closeAll)

    def _imageDisplayChosen(self, choice: str) -> None:
        """Remember the image display for the next start (no live switch)."""
        try:
            save_display_preferences(DisplayPreferences(imageDisplay=choice))
        except OSError as error:
            self.__logger.warning(f'Could not save the image display preference: {error}')
            self.__commChannel.sigStatusMessage.emit(
                f'Could not save the image display preference ({error}).'
            )
            return
        if choice == self.__imageDisplay:
            self.__commChannel.sigStatusMessage.emit('Image display unchanged.')
        else:
            self.__commChannel.sigStatusMessage.emit(
                'Image display saved. It takes effect the next time ImProcess starts.'
            )

    def _closeImageWindows(self):
        """Dispose of the separate image windows (window mode), if there are any."""
        # getattr: this runs on a controller whose construction may have raised.
        manager = getattr(self, 'resultWindowManager', None)
        if manager is None:
            return
        try:
            manager.closeAll()
        except Exception as e:
            self.__logger.warning(f'Failed to close the image windows: {e}')

    # -- View > Layouts: named panel arrangements, per setup --------------------

    def _connectNamedLayouts(self):
        view = self.__mainView
        if not hasattr(view, 'sigSaveLayoutAs'):
            return
        from imswitch.imcommon.model import named_layouts
        from imswitch.improcess.model.processing_config import selected_setup_name

        self._layoutsSetup = selected_setup_name() or '(ImProcess on its own)'
        self._layoutsPath = named_layouts.layoutsFilePath(named_layouts.IMPROCESS_LAYOUTS_FILENAME)
        view.sigSaveLayoutAs.connect(self.saveLayoutAs)
        view.sigSwitchLayout.connect(self.switchLayout)
        view.sigDeleteLayout.connect(self.deleteLayout)
        self.refreshLayoutsMenu()

    def refreshLayoutsMenu(self):
        from imswitch.imcommon.controller import named_layouts_commands as layouts
        layouts.refresh(self.__mainView, self._layoutsSetup, self._layoutsPath)

    def saveLayoutAs(self):
        from imswitch.imcommon.controller import named_layouts_commands as layouts
        layouts.saveAs(self.__mainView, self._layoutsSetup, self.__logger, self._layoutsPath,
                       getState=self.__mainView.getNamedLayoutState)

    def switchLayout(self, name):
        from imswitch.imcommon.controller import named_layouts_commands as layouts
        layouts.switch(self.__mainView, self._layoutsSetup, name, self._layoutsPath,
                       setState=lambda state: _restoreLayoutWithTools(
                           self, state, self.__mainView.setNamedLayoutState))

    def deleteLayout(self):
        from imswitch.imcommon.controller import named_layouts_commands as layouts
        layouts.delete(self.__mainView, self._layoutsSetup, self.__logger, self._layoutsPath)

    def closeEvent(self):
        # The windows go first: they reference the results and the viewer facade
        # that the controllers torn down below own.
        self._closeImageWindows()
        if getattr(self, 'viewerActions', None) is not None:
            try:
                self.viewerActions.detach()
            except Exception:
                self.__logger.debug("Could not detach the viewer actions", exc_info=True)
        # Persist the current dock layout before tearing the controllers down,
        # so the next launch can restore it.
        if self.__guiLayoutStateAdapter is not None:
            try:
                from imswitch.imcommon.model import getWidgetStatePersistence

                getWidgetStatePersistence().saveWidgetState(
                    _GUI_LAYOUT_STATE_KEY, 'default'
                )
            except Exception as e:
                self.__logger.warning(
                    f'Failed to save ImProcess dock layout: {e}'
                )
        self.__factory.closeAllCreatedControllers(waitTimeoutS=5)


class _ROIManagerStateAdapter:
    """Persistence for the ROI manager's sets, owned by the controller (A-09).

    The panel is runtime-loaded, so at startup it usually does not exist yet.
    Two behaviours follow, and both matter:

    * a restore that arrives before the panel is **stashed**, and applied when
      the panel is next built;
    * a save that cannot read a panel falls back to the **last state known** —
      whether that came from a restore this session or from the last
      successful read. Returning an empty state there is the silent data loss
      this class exists to prevent, and there are two ways to reach it: never
      opening the panel, and *closing* it, which leaves the attribute pointing
      at a destroyed C++ object whose every method raises.

    It deliberately does not force the panel open.
    """

    def __init__(self, view: Any, logger: Any = None) -> None:
        self._view = view
        self._logger = logger
        self._stash: Dict[str, Any] | None = None
        # The last state anyone knew about: a restore, or the last time the
        # panel could be read. This is what a closed panel falls back to.
        self._lastKnown: Dict[str, Any] | None = None

    def _panel(self):
        return getattr(self._view, 'roiManagerWidget', None)

    def _fallback(self) -> Dict[str, Any]:
        """What to save when the panel cannot be asked."""
        return dict(self._lastKnown or self._stash or {})

    def getWidgetState(self) -> Dict[str, Any]:
        panel = self._panel()
        if panel is None:
            return self._fallback()
        try:
            payload = panel.roiState()
        except Exception:
            # A destroyed panel raises from every method, including this one.
            # Saving what it last said beats saving nothing.
            if self._logger is not None:
                self._logger.debug('Could not read ROI manager state', exc_info=True)
            return self._fallback()
        self._lastKnown = payload

        from imswitch.imcommon.model import dirtools
        from imswitch.improcess.model.roi_persistence import (
            should_spill,
            spill_marker,
            write_spill,
        )

        if not should_spill(payload):
            return payload
        try:
            write_spill(payload, dirtools.UserFileDirs.Root)
        except Exception:
            # Falling back to the state store is slow but correct; failing to
            # save at all because a file could not be written is not.
            if self._logger is not None:
                self._logger.warning(
                    'Could not write the ROI spill file; keeping the sets in '
                    'the state store instead',
                    exc_info=True,
                )
            return payload
        return spill_marker(payload)

    def setWidgetState(self, state: Dict[str, Any]) -> None:
        if not isinstance(state, dict) or not state:
            return
        from imswitch.imcommon.model import dirtools
        from imswitch.improcess.model.roi_persistence import ROIStateError, unpack

        try:
            sets, active, options, _dropped = unpack(state, dirtools.UserFileDirs.Root)
        except ROIStateError as exc:
            if self._logger is not None:
                self._logger.warning(f'Could not restore ROI sets: {exc}')
            return

        from imswitch.improcess.model.roi_persistence import sets_payload

        payload = sets_payload(sets, active, options)
        self._lastKnown = payload
        panel = self._panel()
        if panel is None:
            # Stashed, applied when the panel is next built.
            self._stash = payload
            return
        try:
            panel.setRoiState(payload)
        except Exception:
            if self._logger is not None:
                self._logger.warning('Could not apply ROI sets', exc_info=True)

    def applyStashTo(self, panel) -> None:
        """Hand a freshly built panel the state that arrived before it existed."""
        if self._stash is None or panel is None:
            return
        try:
            panel.setRoiState(self._stash)
        except Exception:
            if self._logger is not None:
                self._logger.warning('Could not apply stashed ROI sets', exc_info=True)
        else:
            self._stash = None

    def getStateSchemaVersion(self) -> int:
        return 1

    componentName = _ROI_MANAGER_STATE_KEY

    def getComponentState(self) -> Dict[str, Any]:
        return self.getWidgetState()

    def applyComponentState(self, state: Dict[str, Any], *, applyMode: Any = None) -> list:
        self.setWidgetState(state)
        return []


def _restoreLayoutWithTools(controller, state, apply) -> None:
    """Apply a layout state with ``apply`` the way a session restore does:
    the processors of the analysis tools it names re-registered first (so
    their docks come back on a live registry entry), the processor choices
    refreshed, the state applied (which recreates the docks), then the result
    processors and panels wired. Each step but ``apply`` is best-effort."""
    if controller is not None and isinstance(state, dict):
        for tool_id in state.get('runtime_analysis_tool_ids', []) or []:
            try:
                controller._restore_runtime_processor(tool_id)
            except Exception:
                # The view-side restore still brings the dock back even if
                # the processor cannot be re-registered.
                pass
        controller._refresh_runtime_processor_choices()
    apply(state)
    if controller is not None:
        try:
            controller._wire_runtime_result_processors()
        except Exception:
            pass


class _GuiLayoutStateAdapter:
    """Persistence adapter for ImProcess's passive dock layout state."""

    def __init__(self, view: Any, main_controller: Any = None) -> None:
        self._view = view
        self._main_controller = main_controller

    def getWidgetState(self) -> Dict[str, Any]:
        """Return the current GUI layout state."""
        return self._view.getLayoutState()

    def setWidgetState(self, state: Dict[str, Any]) -> None:
        """Restore GUI layout state without triggering hardware actions.

        Re-registers any processors that were runtime-loaded last session so
        their UI docks come back wired to a live registry entry. Then asks
        the view to recreate the matching widget docks (via setLayoutState
        → ensureRuntimeAnalysisWidget) before applying the DockArea state.
        """
        _restoreLayoutWithTools(self._main_controller, state, self._view.setLayoutState)

    def getStateSchemaVersion(self) -> int:
        """Return the GUI layout persistence schema version."""
        return 5

    # The registry (WidgetStatePersistence) speaks the unified state contract;
    # the two methods above are the older names this adapter and its tests use.
    componentName = _GUI_LAYOUT_STATE_KEY

    def getComponentState(self) -> Dict[str, Any]:
        return self.getWidgetState()

    def applyComponentState(self, state: Dict[str, Any], *, applyMode: Any = None) -> list:
        self.setWidgetState(state)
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
