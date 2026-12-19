"""Helpers for reading ImProcess-specific setup configuration.

``load_processing_config`` is the one intentional improcess -> imcontrol edge:
improcess reads the ``processing`` block from the shared ImSwitch setup file,
whose format and selection are owned by imcontrol's config system
(``configfiletools`` / ``SetupInfo``). The import is deliberately kept lazy and
guarded so improcess stays import-time independent of imcontrol and degrades to
standalone defaults when no setup is available (e.g. ``python -m
imswitch.improcess``). Fully inverting this would mean relocating the ImSwitch
config system to imcommon or injecting the parsed block from the launcher; both
are out of scope for the layering pass. The layering guard test allowlists this
module for that reason.
"""

import json
import os
from types import SimpleNamespace
from typing import Any
from pathlib import Path


def hardware_setup_excluded() -> bool:
    """True when this run was started without ImControl on purpose
    (``imswitch --modules improcess``, the ImProcess application).

    ImProcess then neither reads nor resolves the hardware setup -- which
    would import imcontrol's model, its device managers included -- and uses
    its standalone defaults. A modules.json without ImControl is left as it
    was: that run still reads the ``processing`` block of the selected setup.
    """
    from imswitch.imcommon.model import modulesconfigtools

    moduleIds = modulesconfigtools.modulesForThisRun()
    return moduleIds is not None and "imcontrol" not in moduleIds


def _memory_options_from_options_file():
    """``Options.memory`` read straight from the options file, without
    imcontrol: the per-machine limits apply to ImProcess running alone too."""
    from imswitch.imcommon.model import dirtools

    path = os.path.join(dirtools.UserFileDirs.Config, "imcontrol_options.json")
    try:
        with open(path, "r") as optionsFile:
            memory = json.load(optionsFile).get("memory")
    except (OSError, ValueError, AttributeError):
        return None
    return SimpleNamespace(**memory) if isinstance(memory, dict) else None


def selected_setup_path() -> Path | None:
    """Return the active ImControl setup file, if selected and safe to resolve.

    This module is the sole lazy ImProcess -> ImControl config adapter; other
    ImProcess consumers should use it rather than import ImControl directly.
    """
    if hardware_setup_excluded():
        return None
    try:
        from imswitch.imcontrol.model import configfiletools

        options, _ = configfiletools.loadOptions()
        name = str(getattr(options, "setupFileName", "") or "")
        # Relative to the setup folder, subfolders allowed ('mock/x.json'),
        # or absolute; never climbing out of the setup folder with '..'.
        if not name or ".." in Path(name.replace("\\", "/")).parts:
            return None
        return Path(configfiletools.getSetupFilePath(name))
    except (ImportError, OSError, AttributeError):
        return None

def selected_setup_name() -> str | None:
    """The active ImControl setup's file name as ImControl's options name it
    (``mock/x.json``), or ``None`` when ImProcess runs without one: the key
    ImProcess's named layouts are kept under."""
    if hardware_setup_excluded():
        return None
    try:
        from imswitch.imcontrol.model import configfiletools

        options, _ = configfiletools.loadOptions()
        return str(getattr(options, "setupFileName", "") or "") or None
    except (ImportError, OSError, AttributeError, ValueError):
        return None

#: Every key ImProcess reads from the ``processing`` block. The config editor's
#: ImProcess section must offer exactly these (a test holds both directions),
#: and a new flag belongs here the moment a reader for it is written.
#: ``napari_endpoints`` (snake case) is an accepted alias of ``napariEndpoints``
#: read in ``model/napari_endpoints.py``; the editor does not offer it.
PROCESSING_KEYS: frozenset[str] = frozenset({
    # Reconstructors, Processors (the editor's first two pages)
    "reconstructors", "processors",
    # Startup layout
    "parameterPanel", "napariLayerControls", "reconstructionPanel",
    "actionsPanel", "fileWatcherPanel", "multiDataPanel", "currentDataPanel",
    "resultsPanel", "logPanel",
    # Analysis panels
    "graphPanel", "profilePanel", "frcPanel", "projectionPanel",
    "roiStatsPanel", "roiManagerPanel", "segmentationPanel",
    "psfResolutionPanel", "colocalizationPanel", "multicolorPanel",
    "metadataPanel",
    # Localization viewer
    "napariStormViewer", "smlmRenderPanel",
    # Live mode
    "liveStallTimeoutS", "liveViewerUpdateIntervalS",
    "live_display_in_imcontrol",
    # napari plugins
    "napariEndpoints",
    # Calibration (reconstructors/monalisa/setup_defaults.py)
    "monalisa",
})


def load_processing_config(logger: Any = None) -> dict[str, Any]:
    """Return the optional ``processing`` block from the selected setup JSON."""
    return load_processing_setup(logger)[0]


def load_processing_setup(logger: Any = None):
    """Read the processing configuration and viewer summary from the same setup."""
    if hardware_setup_excluded():
        from imswitch.imcommon.model import memory_limits

        memory_limits.configure(_memory_options_from_options_file(), logger=logger)
        if logger is not None:
            logger.info("ImControl is not part of this run; ImProcess uses its "
                        "standalone defaults and reads no hardware setup")
        return {}, None

    from imswitch.imcommon.model.setup_summary import viewerSetupSummary

    try:
        from imswitch.imcontrol.model import configfiletools
        from imswitch.imcontrol.model.SetupInfo import SetupInfo

        options, _ = configfiletools.loadOptions()
        # Same per-machine limits imcontrol adopts at its startup; ImProcess
        # running alone still reads them from the same file.
        from imswitch.imcommon.model import memory_limits
        memory_limits.configure(getattr(options, 'memory', None), logger=logger)
        setup_info = configfiletools.loadSetupInfo(options, SetupInfo)
        catch_all = getattr(setup_info, "_catchAll", None) or {}
        processing_config = catch_all.get("processing", {}) or {}
        summary = viewerSetupSummary(options.setupFileName, setup_info)
        return processing_config if isinstance(processing_config, dict) else {}, summary
    except Exception as exc:
        if logger is not None:
            logger.info(
                f"No setup configuration available ({exc!r}); using standalone defaults"
            )
    return {}, None


def is_graph_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess graph panel should be shown."""
    return bool(processing_config.get("graphPanel", False))


def is_parameter_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the ImProcess parameter panel should be shown at startup."""
    return bool(processing_config.get("parameterPanel", True))


def are_napari_layer_controls_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether napari's built-in layer controls should be shown."""
    return bool(processing_config.get("napariLayerControls", True))


def is_reconstruction_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the reconstruction viewer dock should be shown at startup."""
    return bool(processing_config.get("reconstructionPanel", True))


def is_actions_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the ImProcess DATA processing footer should be shown at startup."""
    return bool(processing_config.get("actionsPanel", True))


def is_file_watcher_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the ImProcess Directory watcher dock should be shown at startup.

    The JSON key stays ``fileWatcherPanel`` (rather than following the panel's
    rename to "Directory watcher") so existing setup files and imcontrol's
    config editor keep working.
    """
    return bool(processing_config.get("fileWatcherPanel", True))


def is_multi_data_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the ImProcess Multidata dock should be shown at startup."""
    return bool(processing_config.get("multiDataPanel", True))


def is_current_data_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the ImProcess Current data dock should be shown at startup."""
    return bool(processing_config.get("currentDataPanel", True))


def is_results_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the ImProcess Results table dock should be shown at startup."""
    return bool(processing_config.get("resultsPanel", True))


def is_profile_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess profile panel should be shown."""
    return bool(processing_config.get("profilePanel", False))


def is_frc_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess FRC panel should be shown."""
    return bool(processing_config.get("frcPanel", False))


def is_roi_stats_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess ROI statistics panel should be shown."""
    return bool(processing_config.get("roiStatsPanel", False))


def is_roi_manager_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess ROI manager panel should be shown."""
    return bool(processing_config.get("roiManagerPanel", False))


def is_projection_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess projection panel should be shown."""
    return bool(processing_config.get("projectionPanel", False))


def is_segmentation_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess segmentation panel should be shown."""
    return bool(processing_config.get("segmentationPanel", False))


def is_psf_resolution_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess PSF resolution panel should be shown."""
    return bool(processing_config.get("psfResolutionPanel", False))


def is_colocalization_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess colocalization panel should be shown."""
    return bool(processing_config.get("colocalizationPanel", False))


def is_metadata_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess file-metadata panel should be shown."""
    return bool(processing_config.get("metadataPanel", False))


def is_log_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the ImProcess log panel starts out visible.

    Off by default, bundle or not: the panel is always built and always one
    click away under View > Log, so starting it closed costs discoverability
    rather than access.
    """
    return bool(processing_config.get("logPanel", False))


def is_napari_storm_viewer_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether localization results render through napari-storm.

    Off by default and additionally gated on the optional ``storm`` extra
    being installed; without either, localization results keep the
    low-resolution histogram preview they carry themselves.
    """
    return bool(processing_config.get("napariStormViewer", False))


def is_smlm_render_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the SMLM point-cloud render-controls panel should be shown."""
    return bool(processing_config.get("smlmRenderPanel", False))


def is_multicolor_panel_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether the optional ImProcess multicolor alignment panel should be shown."""
    return bool(processing_config.get("multicolorPanel", False))


def is_live_display_in_imcontrol_enabled(processing_config: dict[str, Any]) -> bool:
    """Return whether live reconstruction results are also shown in ImControl.

    When ImControl runs in the same session, a live result is bridged into its
    image viewer (see ``ImProcessMainController._bridgeResultToImcontrol``).
    The key keeps its snake_case spelling because renaming it would break
    existing setup files. Off by default.
    """
    return bool(processing_config.get("live_display_in_imcontrol", False))


def plugin_ids_from_config(
    processing_config: dict[str, Any],
) -> tuple[list[str], list[str], bool]:
    """Return reconstructor IDs, processor IDs and whether plugin config was explicit.

    A block that names only one side of the plugin list leaves the other side
    at the standalone default (``view-only`` / ``drift-correct``), the same
    values an absent block gives.
    """
    has_plugin_config = (
        "reconstructors" in processing_config or "processors" in processing_config
    )
    if has_plugin_config:
        return (
            processing_config.get("reconstructors", ["view-only"]),
            processing_config.get("processors", ["drift-correct"]),
            True,
        )
    return ["view-only"], ["drift-correct"], False


def live_stall_timeout_s(processing_config: dict[str, Any]) -> tuple[float | None, bool]:
    """Return the live stall timeout and whether it was explicitly configured.
    
    Returns:
        A tuple of (timeout_value, was_explicit) where:
        - timeout_value: The timeout in seconds (None means disabled)
        - was_explicit: True if the key was present in config, False if absent
    
    Default (key absent): 300.0 seconds.
    Key present and falsy/0/null: disabled (None).
    Key present numeric: that value.
    """
    key = "liveStallTimeoutS"
    if key not in processing_config:
        return (300.0, False)
    
    value = processing_config[key]
    if value is None or value == 0 or not value:
        return (None, True)
    
    try:
        timeout = float(value)
        if timeout > 0:
            return (timeout, True)
        else:
            return (None, True)
    except (TypeError, ValueError):
        return (300.0, True)


def live_viewer_update_interval_s(processing_config: dict[str, Any]) -> float:
    """Minimum wall-clock seconds between live-viewer refreshes.

    In the GPU streaming path this is also the GPU->host (D2H) transfer
    cadence: the reconstruction accumulates on the GPU and is copied back to
    the host buffer only when a viewer refresh is due (or a timepoint
    completes). A smaller value gives a more responsive viewer at the cost of
    more frequent D2H copies; ``0`` refreshes on every frame.

    Default (key absent): 0.2 seconds (5 Hz). Negative or non-numeric values
    fall back to the default.
    """
    key = "liveViewerUpdateIntervalS"
    if key not in processing_config:
        return 0.2
    try:
        value = float(processing_config[key])
    except (TypeError, ValueError):
        return 0.2
    return value if value >= 0.0 else 0.2
