"""Runtime analysis tool descriptors for ImProcess."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RuntimeAnalysisToolSpec:
    """UI/runtime descriptor for a loadable analysis tool."""

    id: str
    title: str
    attribute: str
    widget_kind: str
    processor_id: str | None = None
    category: str = "Other"
    #: One line on what the tool does, shown as its tooltip in the tool menus.
    description: str = ""


@dataclass(frozen=True)
class RuntimeAnalysisPanelShortcut:
    """Always-visible shortcut for opening an interactive analysis panel."""

    id: str
    title: str
    tooltip: str


_PROCESSOR_WIDGET_SPECS = {
    "drift-correct": (
        "Drift correction",
        "driftCorrectProcessorWidget",
        "result-processor",
    ),
    "denoise": ("Denoise", "denoiseProcessorWidget", "result-processor"),
    "projection": ("Projection", "projectionWidget", "result-processor"),
    "segmentation": ("Segmentation", "segmentationWidget", "segmentation"),
    "psf-resolution": ("PSF resolution", "psfResolutionWidget", "psf-resolution"),
    "colocalization": ("Colocalization", "colocalizationWidget", "colocalization"),
    "frc": ("FRC", "frcWidget", "result-processor"),
    "multicolor-registration": ("Multicolor", "multicolorWidget", "multicolor"),
    "multicolor-apply": ("Multicolor", "multicolorWidget", "multicolor"),
}

_NON_PROCESSOR_TOOL_SPECS = {
    "graph": RuntimeAnalysisToolSpec(
        id="graph",
        title="Graph",
        attribute="graphWidget",
        widget_kind="graph",
        processor_id=None,
        category="Exploration",
        description="Plot the current result's curves: FRC, drift traces, profiles, per-plane values.",
    ),
    "console": RuntimeAnalysisToolSpec(
        id="console",
        title="Console",
        attribute="consoleWidget",
        widget_kind="console",
        processor_id=None,
        category="Scripting",
        description="An interactive Python console with the current result at hand.",
    ),
    "profile": RuntimeAnalysisToolSpec(
        id="profile",
        title="Profile",
        attribute="profileWidget",
        widget_kind="profile",
        processor_id=None,
        category="Exploration",
        description="Draw a line on the image and plot the intensity along it, with fits.",
    ),
    "roi-manager": RuntimeAnalysisToolSpec(
        id="roi-manager",
        title="ROI manager",
        attribute="roiManagerWidget",
        widget_kind="roi-manager",
        processor_id=None,
        category="ROI",
        description="Draw, name, save and reuse regions of interest.",
    ),
    "roi-stats": RuntimeAnalysisToolSpec(
        id="roi-stats",
        title="ROI stats",
        attribute="roiStatsWidget",
        widget_kind="roi-stats",
        processor_id=None,
        category="ROI",
        description="Intensity statistics of the image inside each region of interest.",
    ),
    "annotations": RuntimeAnalysisToolSpec(
        id="annotations",
        title="Annotations",
        attribute="annotationWidget",
        widget_kind="annotations",
        processor_id=None,
        category="Visualization",
        description="Add text, arrows, shapes and scale bars to the image, and export it as a figure.",
    ),
    "sorter": RuntimeAnalysisToolSpec(
        id="sorter",
        title="Sorter",
        attribute="sorterWidget",
        widget_kind="sorter",
        processor_id=None,
        category="Exploration",
        description="Go through the results, or the planes of a stack, and sort each with a key: "
        "remove unwanted results, or split a stack into substacks.",
    ),
    "metadata": RuntimeAnalysisToolSpec(
        id="metadata",
        title="Metadata",
        attribute="metadataWidget",
        widget_kind="metadata",
        processor_id=None,
        category="Exploration",
        description="The acquisition metadata stored with the current file.",
    ),
}

_PANEL_SHORTCUTS = (
    RuntimeAnalysisPanelShortcut(
        id="graph",
        title="Graph",
        tooltip="Open the graph panel",
    ),
    RuntimeAnalysisPanelShortcut(
        id="profile",
        title="Profile",
        tooltip="Open the profile panel",
    ),
    RuntimeAnalysisPanelShortcut(
        id="roi-manager",
        title="ROI manager",
        tooltip="Open the ROI manager panel",
    ),
    RuntimeAnalysisPanelShortcut(
        id="roi-stats",
        title="ROI stats",
        tooltip="Open the ROI statistics panel",
    ),
    RuntimeAnalysisPanelShortcut(
        id="projection",
        title="Projection",
        tooltip="Open the projection panel",
    ),
    RuntimeAnalysisPanelShortcut(
        id="segmentation",
        title="Segmentation",
        tooltip="Open the segmentation panel",
    ),
    RuntimeAnalysisPanelShortcut(
        id="metadata",
        title="Metadata",
        tooltip="Open the file metadata panel",
    ),
)


def runtime_analysis_tool_specs(origin: str = "all") -> dict[str, RuntimeAnalysisToolSpec]:
    """Return runtime-loadable analysis tool descriptors.

    ``origin`` mirrors ``available_processor_specs``: ``"builtin"`` for shipped
    tools, ``"user"`` for drop-in plugins, ``"all"`` for both. The
    non-processor panels (Graph/Profile/ROI) are built-in, so they are absent
    from the ``"user"`` view.
    """
    from imswitch.improcess.processors import available_processor_specs, processor_summary

    specs: dict[str, RuntimeAnalysisToolSpec] = {}
    for processor_id, processor_name, processor_category in available_processor_specs(
        origin=origin
    ):
        title, attribute, widget_kind = _PROCESSOR_WIDGET_SPECS.get(
            processor_id,
            (
                str(processor_name or processor_id),
                _generic_processor_attribute(processor_id),
                "result-processor",
            ),
        )
        specs[processor_id] = RuntimeAnalysisToolSpec(
            id=processor_id,
            title=title,
            attribute=attribute,
            widget_kind=widget_kind,
            processor_id=processor_id,
            category=str(processor_category or "Other"),
            description=processor_summary(processor_id),
        )
    if origin in ("all", "builtin"):
        specs.update(_NON_PROCESSOR_TOOL_SPECS)
    if origin in ("all", "user"):
        from imswitch.improcess.model.analysis_tools import available_user_analysis_tools

        for tool_id, tool_cls in available_user_analysis_tools().items():
            # Never allow a user plugin to replace a registered processor/panel.
            if tool_id in specs:
                continue
            specs[tool_id] = RuntimeAnalysisToolSpec(
                id=tool_id,
                title=str(tool_cls.name or tool_id),
                attribute=_generic_analysis_tool_attribute(tool_id),
                widget_kind="analysis-tool",
                category=str(tool_cls.category or "Other"),
            )
    return specs


def builtin_analysis_tool_ids() -> set[str]:
    """Ids reserved by the built-in non-processor panels."""
    return set(_NON_PROCESSOR_TOOL_SPECS)


def runtime_analysis_tool_choices(origin: str = "all") -> list[tuple[str, str]]:
    """Return ``(tool_id, title)`` choices for the runtime-loader combos.

    Tools that share one widget (e.g. multicolor registration + apply both open
    the Multicolor panel) collapse to a single entry; the first (sorted) id wins.
    """
    choices: list[tuple[str, str]] = []
    seen_widgets: set[str] = set()
    for spec in sorted_tool_specs(runtime_analysis_tool_specs(origin=origin).values()):
        if spec.attribute in seen_widgets:
            continue
        seen_widgets.add(spec.attribute)
        choices.append((spec.id, spec.title))
    return choices


def runtime_analysis_panel_shortcuts() -> list[RuntimeAnalysisPanelShortcut]:
    """Return the Fiji-like panel shortcuts available in this build."""
    specs = runtime_analysis_tool_specs()
    return [shortcut for shortcut in _PANEL_SHORTCUTS if shortcut.id in specs]


def runtime_result_processor_ids() -> list[str]:
    """Return runtime tool ids backed by the generic ResultProcessorWidget."""
    return [
        spec.id
        for spec in sorted_tool_specs(runtime_analysis_tool_specs().values())
        if spec.widget_kind == "result-processor" and spec.processor_id is not None
    ]


def _generic_analysis_tool_attribute(tool_id: str) -> str:
    normalized = "".join(char if char.isalnum() else "_" for char in tool_id)
    return f"runtimeAnalysisWidget_{normalized}"
def sorted_tool_specs(specs) -> list[RuntimeAnalysisToolSpec]:
    """``specs`` in menu order: by category (:mod:`..processors.categories`
    order), then title, then id."""
    from imswitch.improcess.processors.categories import category_sort_key

    return sorted(
        specs,
        key=lambda item: (category_sort_key(item.category), item.title.casefold(), item.id),
    )


def _generic_processor_attribute(processor_id: str) -> str:
    normalized = "".join(
        char if char.isalnum() else "_"
        for char in processor_id
    )
    return f"runtimeProcessorWidget_{normalized}"


__all__ = [
    "RuntimeAnalysisPanelShortcut",
    "RuntimeAnalysisToolSpec",
    "runtime_analysis_panel_shortcuts",
    "runtime_analysis_tool_choices",
    "runtime_analysis_tool_specs",
    "runtime_result_processor_ids",
    "sorted_tool_specs",
]


# Copyright (C) 2020-2026 ImSwitch developers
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
