"""Track labelled cells over time with the napari plugin ultrack.

A role model for running another package as a reproducible step: ImSwitch
calls ultrack itself (instead of the user working its dock widget), so the
step has parameters, progress, Cancel, a provenance node and a workflow
replay like any processor, and the node records what made the result:

* the **parameters** shown here, and on the tracks the **complete** ultrack
  configuration the run used (every default, in ultrack's own section
  names), checked against what ultrack actually held before it ran;
* the **solver**, always named (ultrack would otherwise pick Gurobi when it
  is installed and CBC when not), one thread, a time limit;
* the **software** (ultrack, mip/CBC, gurobipy, Python) and the **digests** of
  the labels in and the tracks and segments out, through ``tool_packages``;
* a **fresh database** per run, deleted afterwards, so an earlier run's state
  can never leak into a result.

The kernel is :mod:`imswitch.improcess.analysis.ultrack_tracking`.
"""

from __future__ import annotations

from typing import Callable

from qtpy import QtWidgets

from imswitch.imcommon.model.cancellation import checkpoint
from imswitch.imcommon.model.param_spec import ParamField
from imswitch.imcommon.model.workflow.output_spec import OutputSpec
from imswitch.improcess.analysis import ultrack_tracking as kernel
from imswitch.improcess.model.labels_result import LabelsResult
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.processors.base import Processor, ProcessorOutput

TRACKS_PORT = "tracks"
LABELS_PORT = "labels"


def _time_first(result) -> str:
    """``""`` when ``result`` is a T, (Z,) Y, X labels series, else why not."""
    labels = [str(label).upper() for label in (getattr(result, "axis_labels", None) or [])]
    if labels not in (["T", "Y", "X"], ["T", "Z", "Y", "X"]):
        return (f"ultrack tracks labels over time (axes T, Y, X or T, Z, Y, X); "
                f"'{getattr(result, 'name', 'the input')}' has axes {labels or 'unnamed'}")
    return ""


class UltrackTrackingProcessor(Processor):
    """Labels over time in, tracks and track-labelled segments out."""

    name = "Track cells (ultrack)"
    id = "track-ultrack"
    category = "Tracking"
    kinds = ("labels",)
    #: Two ports of two kinds (tracks and labels): the one declared kind is ``any``.
    output_kind = "any"
    reports_progress = False
    tool_packages = ("ultrack", "mip", "gurobipy")
    citations = ("ultrack",)
    #: From a workflow or script only: any other ultrack setting, as
    #: ``{"segmentation": {...}, "linking": {...}, "tracking": {...}}``.
    extra_param_keys = ("overrides",)

    @classmethod
    def default_params(cls) -> dict:
        return dict(kernel.DEFAULT_PARAMS)

    @classmethod
    def param_spec(cls) -> tuple:
        d = kernel.DEFAULT_PARAMS
        return (
            ParamField("min_area", "int", d["min_area"], label="Min area", min=1, max=None, suffix="px",
                       group="Segments", help="Smallest segment ultrack may keep (segmentation.min_area)."),
            ParamField("max_area", "int", d["max_area"], label="Max area", min=1, max=None, suffix="px",
                       group="Segments", help="Largest segment ultrack may keep (segmentation.max_area)."),
            ParamField("min_frontier", "float", d["min_frontier"], label="Min frontier", min=0.0, max=1.0,
                       decimals=3, group="Segments",
                       help="Boundary strength below which neighbouring segments merge (segmentation.min_frontier)."),
            ParamField("max_distance", "float", d["max_distance"], label="Max distance", min=0.0, max=10**6,
                       decimals=2, suffix="px", group="Linking",
                       help="Farthest a segment may move between frames (linking.max_distance)."),
            ParamField("max_neighbors", "int", d["max_neighbors"], label="Max neighbours", min=1, max=100,
                       group="Linking", help="Candidates considered per segment (linking.max_neighbors)."),
            ParamField("appear_weight", "float", d["appear_weight"], label="Appear weight", min=-100.0,
                       max=0.0, decimals=4, group="Tracking",
                       help="Cost of a track starting mid-movie (tracking.appear_weight)."),
            ParamField("disappear_weight", "float", d["disappear_weight"], label="Disappear weight",
                       min=-100.0, max=0.0, decimals=4, group="Tracking",
                       help="Cost of a track ending mid-movie (tracking.disappear_weight)."),
            ParamField("division_weight", "float", d["division_weight"], label="Division weight", min=-100.0,
                       max=0.0, decimals=4, group="Tracking",
                       help="Cost of a division (tracking.division_weight)."),
            ParamField("solver", "select", d["solver"], label="Solver", options=kernel.SOLVERS,
                       group="Solver", advanced=True,
                       help="CBC is free and always available; Gurobi needs its own licence. "
                            "Named explicitly so a run on another computer uses the same one."),
            ParamField("time_limit_s", "int", d["time_limit_s"], label="Time limit", min=1, max=10**6,
                       suffix="s", group="Solver", advanced=True,
                       help="Longest the solver may search; a run cut short says so in its log."),
            ParamField("solution_gap", "float", d["solution_gap"], label="Solution gap", min=0.0, max=1.0,
                       decimals=4, group="Solver", advanced=True,
                       help="Relative gap at which the solver stops (tracking.solution_gap)."),
        )

    @property
    def applies_to(self) -> Callable[[ProcessingResult], bool]:
        # Offered on every labels result; check_inputs says why one without a
        # leading time axis cannot be tracked, instead of hiding the step.
        return lambda result: True

    def check_inputs(self, results) -> tuple[bool, str]:
        problem = kernel.ultrack_problem()
        if problem:
            return False, problem
        for result in results or ():
            why = _time_first(result)
            if why:
                return False, why
        return True, ""

    def output_spec(self, params: dict | None = None, input_specs=None) -> OutputSpec:
        """``tracks`` (a TracksResult) and ``labels`` (the segments, relabelled
        by track id), so the one declared kind is ``any``."""
        return OutputSpec(ports=(TRACKS_PORT, LABELS_PORT), kind=self.output_kind)

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        from imswitch.improcess.processors.psf_resolution._params import build_form

        return build_form(parent, self.param_spec(), collapsed=("Advanced",))

    def apply(self, result: ProcessingResult, params: dict) -> ProcessorOutput:
        from imswitch.improcess.model.tracks_result import TracksResult

        if not isinstance(result, LabelsResult):
            raise TypeError("ultrack tracking needs a labels result")
        why = _time_first(result)
        if why:
            raise ValueError(why)
        problem = kernel.ultrack_problem()
        if problem:
            raise RuntimeError(problem)
        params = dict(params or {})
        out = kernel.track_labels(result.data, params, overrides=params.get("overrides"), poll=checkpoint)
        scales = list(getattr(result, "axis_scales", None) or [1.0] * len(result.axis_labels))
        spatial_names = [str(label).lower() for label in result.axis_labels[1:]]
        tracks = TracksResult(
            name=f"{result.name} (ultrack tracks)",
            tracks=out.tracks,
            graph=out.graph,
            axis_names=["t", *spatial_names],
            coordinate_scale=[float(v) for v in scales[1:]],
            scale_unit=str(getattr(result, "scale_unit", "") or "px"),
            metadata={
                "ultrack_config": out.config,
                "ultrack_wall_s": round(out.wall_s, 3),
                "ultrack_stages_s": {k: round(v, 3) for k, v in out.stages_s.items()},
                "ultrack_database": "temporary SQLite, created for this run and deleted after it",
                "ultrack_log_tail": out.log[-4000:],
            },
        )
        segments = LabelsResult(
            f"{result.name} (ultrack segments)", out.segments,
            axis_labels=list(result.axis_labels), axis_scales=scales,
            scale_unit=getattr(result, "scale_unit", None),
        )
        segments.adopt_identity_from(result, same_grid=True)
        return ProcessorOutput([tracks, segments], keys=(TRACKS_PORT, LABELS_PORT))


__all__ = ["UltrackTrackingProcessor"]
