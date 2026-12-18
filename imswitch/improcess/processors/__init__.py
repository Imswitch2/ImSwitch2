"""
ImProcess processor plugins.

Processors operate on ProcessingResults and are stackable. They are registered
in the global registry alongside reconstructors.
"""

import inspect

from .base import Processor
from .axis_swap import AxisSwapProcessor
from .background import SubtractBackgroundProcessor
from .channel_merge import ChannelMergeProcessor
from .channel_split import ChannelSplitProcessor
from .colocalization import ColocalizationProcessor
from .combine import StackCombineProcessor
from .deconvolution import RichardsonLucyProcessor
from .denoise import DenoiseProcessor
from .drift_correct import DriftCorrectProcessor
from .dynamic_contrast import DynamicContrastProcessor
from .etsted_pipeline import EtstedPipelineProcessor
from .fiji_macro import FijiMacroProcessor
from .filters import FilterProcessor
from .frc import FRCProcessor
from .image_calculator import ImageCalculatorProcessor
from .placement_overlay import PlacementOverlayProcessor
from .label_morphology import LabelMorphologyProcessor
from .make_composite import MakeCompositeProcessor
from .make_rgb import MakeRGBProcessor
from .math_ops import MathProcessor
from .multicolor_apply import MulticolorApplyProcessor
from .multicolor_registration import MulticolorRegistrationProcessor
from .napari_function import NapariFunctionProcessor
from .in_mask import InMaskProcessor
from .pick import PickProcessor
from .projection import ProjectionProcessor
from .psf_bead_select import PSFBeadSelectProcessor
from .python_step import PythonStepProcessor
from .psf_resolution import PSFResolutionProcessor
from .regionprops import RegionPropsProcessor
from .roi_dff import RoiDffProcessor
from .bead_fwhm import BeadFwhmProcessor
from .scale_type import ConvertTypeProcessor, ResizeProcessor
from .segmentation import SegmentationProcessor
from .threshold import ThresholdProcessor
from .transform import TransformProcessor
from .smlm_drift import SmlmDriftProcessor
from .smlm_drift_apply import SmlmApplyDriftProcessor
from .smlm_drift_comet import SmlmCometDriftProcessor
from .track_ultrack import UltrackTrackingProcessor
from .smlm_filter import SmlmFilterProcessor
from .smlm_group import SmlmGroupProcessor
from .smlm_render import SmlmRenderProcessor
from .spot_count import SpotCountProcessor
from .stack_split import StackSplitProcessor
from .stack_subset import StackSubsetProcessor
from .table_to_localizations import TableToLocalizationsProcessor
from .tile_spots import TileSpotsProcessor


_AVAILABLE_PROCESSOR_CLASSES = {
    'axis-swap': AxisSwapProcessor,
    'channel-merge': ChannelMergeProcessor,
    'channel-split': ChannelSplitProcessor,
    'colocalization': ColocalizationProcessor,
    'convert-type': ConvertTypeProcessor,
    'drift-correct': DriftCorrectProcessor,
    'dynamic-contrast': DynamicContrastProcessor,
    'etsted-pipeline': EtstedPipelineProcessor,
    'filter': FilterProcessor,
    'frc': FRCProcessor,
    'image-calculator': ImageCalculatorProcessor,
    'in-mask': InMaskProcessor,
    'label-morphology': LabelMorphologyProcessor,
    'make-composite': MakeCompositeProcessor,
    'make-rgb': MakeRGBProcessor,
    'math': MathProcessor,
    'multicolor-apply': MulticolorApplyProcessor,
    'multicolor-registration': MulticolorRegistrationProcessor,
    'napari-function': NapariFunctionProcessor,
    'denoise': DenoiseProcessor,
    'deconvolve-rl': RichardsonLucyProcessor,
    'pick': PickProcessor,
    'placement-overlay': PlacementOverlayProcessor,
    'projection': ProjectionProcessor,
    'psf-bead-select': PSFBeadSelectProcessor,
    'python': PythonStepProcessor,
    'psf-resolution': PSFResolutionProcessor,
    'regionprops': RegionPropsProcessor,
    'bead-fwhm': BeadFwhmProcessor,
    'resize': ResizeProcessor,
    'roi-dff': RoiDffProcessor,
    'segmentation': SegmentationProcessor,
    'subtract-background': SubtractBackgroundProcessor,
    'threshold': ThresholdProcessor,
    'tile-spots': TileSpotsProcessor,
    'transform': TransformProcessor,
    'smlm-drift': SmlmDriftProcessor,
    'smlm-drift-apply': SmlmApplyDriftProcessor,
    'smlm-drift-comet': SmlmCometDriftProcessor,
    'track-ultrack': UltrackTrackingProcessor,
    'fiji-macro': FijiMacroProcessor,
    'smlm-filter': SmlmFilterProcessor,
    'smlm-group': SmlmGroupProcessor,
    'smlm-render': SmlmRenderProcessor,
    'spot-count': SpotCountProcessor,
    'stack-combine': StackCombineProcessor,
    'stack-split': StackSplitProcessor,
    'stack-subset': StackSubsetProcessor,
    'table-to-localizations': TableToLocalizationsProcessor,
}

# User drop-in analysis plugins discovered from the plugins directory
# (imswitch/improcess/plugins). Populated at ImProcess startup by
# load_user_plugins(); empty until then, so importing this package never runs
# user code. Built-in ids always win a collision (enforced at load time), so a
# stray file cannot shadow a core processor.
_USER_PROCESSOR_CLASSES: dict[str, type] = {}


def _all_processor_classes() -> dict[str, type]:
    """Built-in processor classes plus discovered user drop-in plugins."""
    return {**_AVAILABLE_PROCESSOR_CLASSES, **_USER_PROCESSOR_CLASSES}


def _install_user_processor_classes(
    classes: dict[str, type],
) -> tuple[list[str], list]:
    """Replace the user table with ``classes``; built-in ids win a collision.

    Called by :func:`imswitch.improcess.plugins.load_user_plugins` with what
    one scan of the folder defined. Returns ``(installed_ids, errors)``.
    """
    from imswitch.improcess.plugins.user_plugins import PluginLoadError

    _USER_PROCESSOR_CLASSES.clear()
    installed: list[str] = []
    errors: list = []
    for processor_id, processor_cls in classes.items():
        if processor_id in _AVAILABLE_PROCESSOR_CLASSES:
            errors.append(
                PluginLoadError(
                    path=getattr(processor_cls, "__module__", processor_id),
                    message=(
                        f"Plugin processor id {processor_id!r} collides with a "
                        f"built-in; the built-in is kept."
                    ),
                )
            )
            continue
        _USER_PROCESSOR_CLASSES[processor_id] = processor_cls
        installed.append(processor_id)
    return installed, errors


def load_user_plugins(directory: str | None = None) -> tuple[list[str], list]:
    """Discover user drop-in plugins and register the processors for use.

    One scan of the folder installs both the processor and the reconstructor
    tables (see :func:`imswitch.improcess.plugins.load_user_plugins`); this
    returns the processor side, ``(loaded_ids, errors)``, for callers that
    only deal in processors. Discovered processors show up in every
    enumeration (runtime tool loader, config validation) and can be
    instantiated by id like a built-in. Built-in ids take precedence: a user
    plugin that reuses a built-in id is rejected with a recorded error.

    Never raises — discovery is tolerant.
    """
    from imswitch.improcess.plugins.user_plugins import load_user_plugins as _load_all

    loaded = _load_all(directory)
    return list(loaded.processors), list(loaded.errors)


def clear_user_plugins() -> None:
    """Forget all discovered user plugins (test/reset helper)."""
    _USER_PROCESSOR_CLASSES.clear()


def available_processor_ids() -> list[str]:
    """Return processor IDs (built-in + user plugins) accepted by config."""
    return sorted(_all_processor_classes())


def available_processor_choices() -> list[tuple[str, str]]:
    """Return processor ids and display names (built-in + user plugins)."""
    return sorted(
        (processor_id, plugin_cls.name)
        for processor_id, plugin_cls in _all_processor_classes().items()
    )


def available_processor_specs(origin: str = "all") -> list[tuple[str, str, str]]:
    """Return processor ids, display names and categories.

    ``origin`` selects the source table: ``"builtin"`` for the shipped
    processors, ``"user"`` for discovered drop-in plugins, ``"all"`` (default)
    for both merged. The UI uses the split origins to keep built-in tools and
    drop-in plugins in separate toolbars.
    """
    if origin == "builtin":
        classes = dict(_AVAILABLE_PROCESSOR_CLASSES)
    elif origin == "user":
        classes = dict(_USER_PROCESSOR_CLASSES)
    elif origin == "all":
        classes = _all_processor_classes()
    else:
        raise ValueError(f"Unknown processor origin: {origin!r}")
    return sorted(
        (
            processor_id,
            plugin_cls.name,
            getattr(plugin_cls, "category", "Other"),
        )
        for processor_id, plugin_cls in classes.items()
    )


def processor_summary(processor_id: str) -> str:
    """One line saying what a processor does: its ``description`` attribute if
    it declares one, else the first line of its class docstring, with the
    reST/Markdown emphasis and code marks a tooltip would show literally
    removed. ``""`` for an unknown id or an undocumented class."""
    plugin_cls = _all_processor_classes().get(processor_id)
    if plugin_cls is None:
        return ""
    text = str(getattr(plugin_cls, "description", "") or "").strip()
    if not text:
        doc = inspect.getdoc(plugin_cls) or ""
        if inspect.getdoc(Processor) == doc:
            return ""  # inherited from the base class, says nothing
        text = doc.strip().split("\n\n", 1)[0].replace("\n", " ")
    for mark in ("**", "``", "`"):
        text = text.replace(mark, "")
    return " ".join(text.split())


def register_processor_by_id(registry, processor_id: str) -> Processor:
    """Instantiate and register one processor (built-in or user plugin) by id."""
    try:
        plugin_cls = _all_processor_classes()[processor_id]
    except KeyError as exc:
        raise KeyError(f"Unknown processor id: {processor_id!r}") from exc
    plugin = plugin_cls()
    registry.register_processor(plugin)
    return plugin


#: Built-ins that come with another: a preset listing the first gets the
#: others too, so what its panel publishes can be processed further and a
#: recorded workflow with that step replays. ``psf-bead-select`` works only on
#: ``psf-resolution``'s measurement.
COMPANION_PROCESSORS: dict[str, tuple[str, ...]] = {
    "psf-resolution": ("psf-bead-select",),
}


def _register_user_plugin(register, plugin_id, plugin_class, kind) -> None:
    """Instantiate and register one drop-in plugin; a plugin that cannot be
    built (its constructor raises, an abstract method is missing) is logged
    and left out, not allowed to stop ImProcess from starting."""
    try:
        register(plugin_class())
    except Exception as error:
        import logging
        logging.getLogger("imswitch.improcess.plugins").warning(
            "Drop-in %s %r could not be created and is left out: %s: %s",
            kind, plugin_id, type(error).__name__, error, exc_info=True)


def register_default_processors(registry, filter_ids: list[str] | None = None) -> None:
    """
    Register built-in processors plus all discovered user drop-in plugins.

    Built-ins are gated by config (``filter_ids``); user plugins are gated by
    their presence on disk, so a dropped-in plugin is always active. A listed
    built-in brings its :data:`COMPANION_PROCESSORS`.

    Args:
        registry: Plugin registry to populate.
        filter_ids: Optional list of built-in processor ids to register. None
            registers all built-ins.
    """
    if filter_ids is None:
        to_register = list(_AVAILABLE_PROCESSOR_CLASSES.items())
    else:
        all_classes = _all_processor_classes()
        unknown = [pid for pid in filter_ids if pid not in all_classes]
        if unknown:
            raise KeyError(
                f"Unknown processor id(s): {unknown}. "
                f"Available processors: {available_processor_ids()}"
            )
        ids = list(filter_ids)
        for pid in filter_ids:
            ids += [c for c in COMPANION_PROCESSORS.get(pid, ()) if c not in ids]
        to_register = [(pid, all_classes[pid]) for pid in ids]

    registered_ids = set()
    for pid, plugin_cls in to_register:
        registry.register_processor(plugin_cls())
        registered_ids.add(pid)

    # User drop-in plugins: active whenever present, regardless of the built-in
    # filter (unless already registered via an explicit filter id).
    for pid, plugin_cls in _USER_PROCESSOR_CLASSES.items():
        if pid in registered_ids:
            continue
        _register_user_plugin(registry.register_processor, pid, plugin_cls, "processor")


__all__ = [
    "AxisSwapProcessor",
    "Processor",
    "ChannelMergeProcessor",
    "ChannelSplitProcessor",
    "ColocalizationProcessor",
    "ConvertTypeProcessor",
    "DriftCorrectProcessor",
    "EtstedPipelineProcessor",
    "FilterProcessor",
    "FRCProcessor",
    "ImageCalculatorProcessor",
    "PlacementOverlayProcessor",
    "LabelMorphologyProcessor",
    "MakeCompositeProcessor",
    "MakeRGBProcessor",
    "MathProcessor",
    "MulticolorApplyProcessor",
    "MulticolorRegistrationProcessor",
    "DenoiseProcessor",
    "RichardsonLucyProcessor",
    "InMaskProcessor",
    "PickProcessor",
    "ProjectionProcessor",
    "PSFBeadSelectProcessor",
    "PythonStepProcessor",
    "PSFResolutionProcessor",
    "RegionPropsProcessor",
    "ResizeProcessor",
    "SegmentationProcessor",
    "SubtractBackgroundProcessor",
    "ThresholdProcessor",
    "TransformProcessor",
    "SmlmApplyDriftProcessor",
    "SmlmDriftProcessor",
    "SmlmFilterProcessor",
    "SmlmGroupProcessor",
    "SmlmRenderProcessor",
    "StackCombineProcessor",
    "StackSplitProcessor",
    "StackSubsetProcessor",
    "available_processor_choices",
    "available_processor_ids",
    "available_processor_specs",
    "processor_summary",
    "register_processor_by_id",
    "register_default_processors",
    "load_user_plugins",
    "clear_user_plugins",
]


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version).
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
