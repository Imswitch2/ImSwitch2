"""Drift correction through COMET (``comet-smlm`` on PyPI).

COMET (Cost-function Optimized Maximal Overlap Drift EsTimation,
https://github.com/gpufit/Comet) estimates one drift vector per time window
by maximising the overlap of every pair of localizations within
``max_drift_nm`` of each other across windows, refining the kernel width
from coarse to fine, and interpolating the window drifts to a per-frame
curve. It corrects x, y and z. It runs on numba-cuda, PyTorch or a
numba-compiled CPU kernel; COMET picks the fastest it finds unless told.

The package is optional and is looked for the moment the panel is built:
without it the panel says how to install it, keeps its controls and the
Run button off, and offers **Check again** for after a ``pip install`` in
the running session. The processor's ``check_inputs`` gate says the same, so
a workflow is refused before it starts; a headless ``apply`` without the
package fails with the same message.

The panel asks how the acquisition is cut into windows (500 localizations
per window by default), for the largest drift expected, the backend, and
what the drift is estimated from: every localization or one mean per linked
emitter, a random share of them (*Keep localizations*), and without the
fiducial beads ticked in the *Fiducials* section. Whatever it is estimated
from, the drift is applied to every localization. Before the run the pairs
are counted and the memory they need is held against this machine's; a run
over the comfortable budget asks first (headless: ``allow_over_budget``).
The kernel width the refinement stops at is fixed at
:data:`TARGET_SIGMA_NM`. Everything else -- the initial kernel width (a
third of the maximum drift), no boxcar smoothing, cubic interpolation -- is
COMET's own default (``comet_run_kd`` in ``comet-smlm`` 1.2.0) and is not
offered. A headless caller may additionally cap the localizations per window
and seed that cap (:attr:`SmlmCometDriftProcessor.extra_param_keys`).

The Qt-free pieces (the input, the memory rule, the progress, the drift as a
:class:`~imswitch.improcess.analysis.smlm_comet.DriftModel` that can be saved
and applied to another table) are in :mod:`imswitch.improcess.analysis.smlm_comet`.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.cancellation import checkpoint
from imswitch.improcess.analysis.smlm_comet import (
    DriftModel,
    FiducialCandidate,
    MemoryEstimate,
    RunProgress,
    correct_localizations,
    detect_fiducials,
    estimate_memory,
    exclusion_mask,
    group_means,
    normalize_discs,
    prepare_input,
    subsample,
)
from imswitch.improcess.model.localization_result import LocalizationResult
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.processors.base import (
    Processor,
    ProcessorInputError,
    ProcessorOutput,
)
from imswitch.improcess.processors.execution import report_progress
from imswitch.improcess.processors.smlm_drift.save_dialog import ask_and_save_drift
from imswitch.improcess.processors.smlm_drift.result import (
    DriftCorrectedLocalizationResult,
)

#: Import name of the ``comet-smlm`` distribution.
_PACKAGE = "comet"

#: Names the package itself rather than the ``imswitch2[comet]`` extra: an
#: editable install made before the extra existed does not know it, and
#: pip then reports "does not provide the extra" and installs nothing.
INSTALL_HINT = "pip install comet-smlm"

#: Kernel width (nm) the coarse-to-fine refinement stops at, for every run
#: from this processor. Fixed for now; COMET's own default is 1 nm.
TARGET_SIGMA_NM = 10.0

#: Window (segmentation) modes, as ``comet_run_kd(segmentation_mode=...)``
#: numbers them. The panel defaults to localizations per window.
WINDOW_MODES: dict[str, int] = {"localizations": 1, "frames": 2, "windows": 0}

_WINDOW_MODE_LABELS: dict[str, str] = {
    "localizations": "Localizations per window",
    "frames": "Frames per window",
    "windows": "Number of windows",
}

DEFAULT_WINDOW_MODE = "localizations"
#: napari-storm's default is 60 localizations per window; ImSwitch2 keeps 500.
DEFAULT_WINDOW_SIZE = 500

#: What the drift is estimated from: every localization, or one mean position
#: per linked emitter. It is applied to every localization either way.
INPUT_MODES: tuple[str, ...] = ("localizations", "groups")

_INPUT_MODE_LABELS: dict[str, str] = {
    "localizations": "Localizations",
    "groups": "Group means",
}

DEFAULT_INPUT_MODE = "localizations"
#: Link radius of the group means; the default of *SMLM group/link*.
DEFAULT_GROUP_RADIUS_NM = 50.0

#: Pair count above which COMET's own safety check warns: runs above it are
#: slow and usually need the per-window cap; billions exhaust memory.
PAIR_WARNING_THRESHOLD = 500_000_000

#: What a run does: ``run`` corrects the drift; ``estimate`` only counts the
#: pairs and the memory they need, says so, and publishes nothing (the
#: panel's button goes through the two in turn); ``fiducials`` only looks
#: for fiducial beads (the panel's **Detect**).
STAGES: tuple[str, ...] = ("run", "estimate", "fiducials")

#: Progress lines are printed every this many cost-function evaluations of
#: an optimizer step; every evaluation would flood the panel.
_EVALUATION_REPORT_EVERY = 25

#: ``comet_run_kd(mode=...)`` options plus ``auto`` (COMET's own choice,
#: :func:`comet.best_backend`). The ``_qc`` variants flag and drop windows
#: whose optimisation looks flawed.
BACKENDS: tuple[str, ...] = ("auto", "cuda", "cuda_qc", "torch", "torch_qc", "cpu")


def comet_problem() -> str:
    """Why COMET cannot run here, or ``""`` when it can.

    The package is imported for real rather than merely looked up, so an
    installation that is present but broken (a numba that does not load,
    say) is reported as that and not as ready. Once imported it sits in
    ``sys.modules``, so asking again is free.
    """
    try:
        importlib.import_module(_PACKAGE)
    except ImportError:
        return (
            "COMET drift correction needs the optional 'comet-smlm' package "
            f"({INSTALL_HINT})."
        )
    except Exception as exc:  # noqa: BLE001 - a broken install is reported, not raised
        return (
            "The optional 'comet-smlm' package is installed but cannot be "
            f"imported ({exc!r}); reinstall it with {INSTALL_HINT}."
        )
    return ""


def recheck_comet() -> str:
    """:func:`comet_problem` after the import system forgets what it cached.

    A package installed while ImSwitch2 was running is otherwise invisible
    to it until a restart.
    """
    importlib.invalidate_caches()
    return comet_problem()


def comet_installed() -> bool:
    """Whether ``comet-smlm`` imports."""
    return not comet_problem()


def _require_comet():
    problem = comet_problem()
    if problem:
        raise RuntimeError(problem)
    return importlib.import_module(_PACKAGE)


def _estimate_pairs(comet, coordinates: np.ndarray, radius_nm: float) -> int | None:
    """COMET's exact count of the pairs its search will find, or ``None``.

    ``None`` when this COMET has no ``estimate_pairs`` to ask (an older
    release, or a stand-in in a test); the run then simply goes ahead.
    """
    estimate = getattr(comet, "estimate_pairs", None)
    if estimate is None:
        try:
            estimate = importlib.import_module(f"{_PACKAGE}.core.pair_indices").estimate_pairs
        except Exception:  # noqa: BLE001 - the estimate is a courtesy, not the run
            return None
    return int(estimate(coordinates, float(radius_nm)))


#: :attr:`_Settings.input_key` of the defaults: every localization, all kept.
DEFAULT_INPUT_KEY: tuple = ("localizations", (), (), ())


@dataclass(frozen=True)
class FiducialDetection:
    """The fiducial candidates of one table, as the ``fiducials`` stage found them."""

    result_uid: str | None
    n_locs: int
    max_drift_nm: float
    candidates: tuple[FiducialCandidate, ...]

    def matches(self, result_uid, n_locs: int) -> bool:
        return self.result_uid == result_uid and self.n_locs == int(n_locs)


@dataclass(frozen=True)
class PairEstimate:
    """The pair count of one table at one maximum drift.

    What the estimate stage leaves behind for the run stage, and for the
    panel: the count is only good for the table, the radius and the rows
    estimated from (``input_key``: input mode, share kept, excluded discs)
    it was made for, so all are kept with it.
    """

    result_uid: str | None
    n_locs: int
    max_drift_nm: float
    pairs: int
    input_key: tuple = field(default=DEFAULT_INPUT_KEY)

    def matches(
        self, result_uid, n_locs: int, max_drift_nm: float, input_key: tuple | None = None
    ) -> bool:
        return (
            self.result_uid == result_uid
            and self.n_locs == int(n_locs)
            and abs(self.max_drift_nm - float(max_drift_nm)) < 1e-9
            and self.input_key == (DEFAULT_INPUT_KEY if input_key is None else input_key)
        )

    @property
    def huge(self) -> bool:
        return self.pairs > PAIR_WARNING_THRESHOLD


class ProgressReporter:
    """Turns COMET's ``progress(stage, info)`` reports into lines for the panel.

    Printed, because the panel streams what a processor prints while it runs
    (its ``output_appended`` hook); every report is also a cancellation
    checkpoint, so **Cancel** lands at the next one. Evaluations, which COMET
    reports after every cost-function call, are thinned to one line in
    :data:`_EVALUATION_REPORT_EVERY`.

    With a ``tracker`` (:class:`~imswitch.improcess.analysis.smlm_comet.RunProgress`)
    each report also becomes a structured progress event for the panel's
    bar, handed to ``emit``: the step of how many, the kernel width, the
    time left. Only when the bar or its sentence would change, so an
    evaluation every few milliseconds does not queue a GUI update each.
    """

    def __init__(self, write=print, tracker=None, emit=None):
        self._write = write
        self._tracker = tracker
        self._emit = emit
        self._shown = None

    def __call__(self, stage: str, info: dict | None = None) -> None:
        checkpoint()
        info = dict(info or {})
        line = self.describe(stage, info)
        if line:
            self._write(line)
        if self._tracker is not None and self._emit is not None:
            event = self._tracker.update(stage, info)
            shown = (event.completed, event.text)
            if shown != self._shown:
                self._shown = shown
                self._emit(event)

    @staticmethod
    def describe(stage: str, info: dict) -> str:
        if stage == "segmentation":
            return (
                f"{info.get('n_segments', '?')} windows over "
                f"{int(info.get('n_locs_valid', 0)):,} localizations "
                f"(median {info.get('median_locs_per_segment', 0.0):.0f} per window)"
            )
        if stage == "pairs_start":
            return f"Searching pairs within {info.get('radius_nm', 0.0):g} nm..."
        if stage == "pairs_done":
            line = f"{int(info.get('n_pairs', 0)):,} pairs found"
            if info.get("auto_downsampled"):
                line += (
                    f"; windows were capped to {info.get('max_locs_per_segment')} "
                    f"localizations to fit in memory"
                )
            return line
        if stage == "run_start":
            line = f"Optimizer step {info.get('run', '?')}: kernel {info.get('sigma_nm', 0.0):g} nm"
            if info.get("n_failures"):
                line += f" ({info['n_failures']} failed so far)"
            return line
        if stage == "evaluation":
            count = int(info.get("n_evaluations", 0))
            if count % _EVALUATION_REPORT_EVERY:
                return ""
            return (
                f"  step {info.get('run', '?')}: {count} evaluations, "
                f"cost {float(info.get('cost', float('nan'))):.4g}"
            )
        if stage == "run_end":
            verdict = "accepted" if info.get("accepted") else "not accepted"
            return (
                f"  step {info.get('run', '?')} done at {info.get('sigma_nm', 0.0):g} nm: "
                f"{verdict} after {info.get('nit', '?')} iterations "
                f"({info.get('nfev', '?')} evaluations)"
            )
        if stage == "interpolation":
            return (
                f"Interpolating {info.get('n_valid_segments', '?')} window drifts "
                f"to a per-frame curve"
            )
        if stage == "apply":
            return f"Correcting {int(info.get('n_locs', 0)):,} localizations"
        return ""


def _optional_positive(value, cast):
    """``None`` (or anything non-positive) means "not set"."""
    if value is None:
        return None
    number = cast(value)
    return number if number > 0 else None


@dataclass(frozen=True)
class _Settings:
    """A run's parameters, read and checked once."""

    window_mode: str
    window_size: int
    max_drift_nm: float
    backend: str
    stage: str
    input_mode: str
    group_radius_nm: float
    group_dark_frames: int
    keep_percent: float
    seed: int | None
    discs: tuple
    allow_over_budget: bool
    max_locs_per_window: int | None

    @property
    def input_key(self) -> tuple:
        """What decides the rows COMET estimates from; see :func:`estimate_input_key`."""
        grouping = (
            (self.group_radius_nm, self.group_dark_frames) if self.input_mode == "groups" else ()
        )
        sampling = (
            (self.keep_percent, 0 if self.seed is None else self.seed)
            if self.keep_percent < 100
            else ()
        )
        return (self.input_mode, grouping, sampling, self.discs)


def read_params(params: dict | None) -> _Settings:
    """``params`` checked and typed; raises ``ValueError`` naming what is wrong."""
    params = dict(params or {})
    window_mode = str(params.get("window_mode", DEFAULT_WINDOW_MODE))
    if window_mode not in WINDOW_MODES:
        raise ValueError(
            f"Unknown window mode {window_mode!r}; expected one of {list(WINDOW_MODES)}"
        )
    window_size = _optional_positive(params.get("window_size", DEFAULT_WINDOW_SIZE), int)
    if window_size is None:
        raise ValueError(
            "window_size must be a positive count: localizations per window, "
            "frames per window or the number of windows, by window_mode"
        )
    max_drift_nm = float(params.get("max_drift_nm", 300.0))
    if max_drift_nm <= 0:
        raise ValueError("max_drift_nm must be positive")
    backend = str(params.get("backend", "auto"))
    if backend not in BACKENDS:
        raise ValueError(f"Unknown backend {backend!r}; expected one of {BACKENDS}")
    stage = str(params.get("stage", "run"))
    if stage not in STAGES:
        raise ValueError(f"Unknown stage {stage!r}; expected one of {STAGES}")
    input_mode = str(params.get("input_mode", DEFAULT_INPUT_MODE))
    if input_mode not in INPUT_MODES:
        raise ValueError(f"Unknown input mode {input_mode!r}; expected one of {INPUT_MODES}")
    group_radius_nm = float(params.get("group_radius_nm", DEFAULT_GROUP_RADIUS_NM))
    group_dark_frames = int(params.get("group_dark_frames", 0))
    if input_mode == "groups" and (group_radius_nm <= 0 or group_dark_frames < 0):
        raise ValueError(
            "Group means need a positive group_radius_nm and a non-negative group_dark_frames"
        )
    keep_percent = float(params.get("keep_percent", 100))
    if not 1 <= keep_percent <= 100:
        raise ValueError("keep_percent must be between 1 and 100")
    return _Settings(
        window_mode=window_mode,
        window_size=int(window_size),
        max_drift_nm=max_drift_nm,
        backend=backend,
        stage=stage,
        input_mode=input_mode,
        group_radius_nm=group_radius_nm,
        group_dark_frames=group_dark_frames,
        keep_percent=keep_percent,
        seed=None if params.get("seed") is None else int(params["seed"]),
        discs=normalize_discs(params.get("exclude_discs_nm")),
        allow_over_budget=bool(params.get("allow_over_budget", False)),
        max_locs_per_window=_optional_positive(params.get("max_locs_per_window"), int),
    )


def estimate_input_key(params: dict | None) -> tuple:
    """What, besides the table and the max drift, a pair count is good for.

    The input mode with its grouping, the share kept with its seed, the
    excluded discs: change any and COMET estimates from other rows, so the
    count has to be made again.
    """
    return read_params({**(params or {}), "stage": "run"}).input_key


def build_estimate_input(locs, settings: _Settings, report=None) -> tuple[np.ndarray, dict]:
    """``(data (N, 4), info)``: the rows COMET estimates the drift from.

    In this order: rows inside the excluded discs are dropped, the rest
    are replaced by their group means (input mode ``groups``), and a
    reproducible random share of what is left is kept. ``info`` counts
    each step. The drift is applied to every row of ``locs`` whatever
    this leaves.
    """
    report = report or (lambda stage, info=None: None)
    table = np.asarray(locs).view(np.recarray)
    info = {"rows_total": int(len(table)), "rows_excluded": 0, "groups": None}
    if settings.discs:
        inside = exclusion_mask(np.column_stack([table.x_nm, table.y_nm]), settings.discs)
        info["rows_excluded"] = int(np.count_nonzero(inside))
        table = table[~inside]
        if len(table) == 0:
            raise ValueError("Every localization lies inside an excluded disc")
    if settings.input_mode == "groups":
        report("grouping", {})
        coords, frames = group_means(
            table, radius_nm=settings.group_radius_nm, max_dark_frames=settings.group_dark_frames
        )
        info["groups"] = int(len(frames))
    else:
        coords = np.column_stack([table.x_nm, table.y_nm, table.z_nm])
        frames = np.asarray(table.frame)
    data = subsample(
        prepare_input(coords, frames),
        settings.keep_percent,
        0 if settings.seed is None else settings.seed,
    )
    info["rows_used"] = int(len(data))
    return data, info


class SmlmCometDriftProcessor(Processor):
    """All-pairs drift correction through the optional COMET package."""

    name = "COMET drift correction"
    id = "smlm-drift-comet"
    tool_packages = ("comet-smlm",)
    category = "SMLM"
    kinds = ("localization",)
    output_kind = "localization"
    #: The panel shows a bar: the step, the kernel width and the time left
    #: (:class:`~imswitch.improcess.analysis.smlm_comet.CometProgress`).
    reports_progress = True
    #: What the bar says before the first report arrives.
    progress_start_text = "Starting…"
    #: Taken from a workflow or a script, not offered in the panel: a random
    #: cap on the localizations per window, to bound memory and time (COMET
    #: lowers it by itself if the pair search runs out of memory), and a seed.
    #: The seed makes a capped run repeat exactly and picks the random share
    #: of ``keep_percent`` (seed 0 when not given, so that share always
    #: repeats).
    extra_param_keys = ("max_locs_per_window", "seed")

    @classmethod
    def default_params(cls) -> dict:
        return {
            "window_mode": DEFAULT_WINDOW_MODE,
            "window_size": DEFAULT_WINDOW_SIZE,
            "max_drift_nm": 300.0,
            "backend": "auto",
            "input_mode": DEFAULT_INPUT_MODE,
            "group_radius_nm": DEFAULT_GROUP_RADIUS_NM,
            "group_dark_frames": 0,
            "keep_percent": 100,
            "exclude_discs_nm": [],
            "allow_over_budget": False,
            "stage": "run",
        }

    #: The panel hands over ``estimate`` until the pairs are counted, so its
    #: value is not the declared default by design.
    default_params_volatile = ("stage",)

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField(
                "window_mode", "select", DEFAULT_WINDOW_MODE, label="Window mode",
                options=tuple(WINDOW_MODES),
                help="What 'Window size' counts (COMET segmentation_mode).",
            ),
            ParamField(
                "window_size", "int", DEFAULT_WINDOW_SIZE, label="Window size", min=1,
                max=None,
                help="Localizations per window, frames per window or the number of "
                     "windows, by 'Window mode'. Enough windows to resolve the drift, "
                     "enough localizations per window to constrain it. napari-storm "
                     "defaults to 60 localizations per window.",
            ),
            ParamField(
                "max_drift_nm", "float", 300.0, label="Max drift", min=1, max=1_000_000,
                decimals=1, suffix="nm",
                help="Largest drift expected over the acquisition; also the "
                     "neighbour-search radius (COMET default 300 nm). The refinement "
                     "starts from a kernel a third as wide.",
            ),
            ParamField(
                "backend", "select", "auto", label="Backend", options=BACKENDS,
                help="auto = the fastest COMET finds (numba-cuda, torch with CUDA, "
                     "else the CPU kernel). _qc variants drop windows whose fit "
                     "looks flawed.",
            ),
            ParamField(
                "input_mode", "select", DEFAULT_INPUT_MODE, label="Input",
                options=INPUT_MODES,
                help="What the drift is estimated from: every localization, or one "
                     "mean position per linked emitter (groups). The drift is "
                     "applied to every localization either way.",
            ),
            ParamField(
                "group_radius_nm", "float", DEFAULT_GROUP_RADIUS_NM, label="Group radius",
                min=0.1, max=100000, decimals=2, suffix="nm",
                help="Link radius of the group means (input 'groups'), as SMLM group/link.",
            ),
            ParamField(
                "group_dark_frames", "int", 0, label="Group dark frames", min=0, max=1000,
                help="Frames an emitter may stay dark within one group (input 'groups').",
            ),
            ParamField(
                "keep_percent", "int", 100, label="Keep localizations", min=1, max=100,
                suffix="%",
                help="Random share of the input the drift is estimated from; the "
                     "pairs, and with them memory and time, fall with its square. "
                     "The same share is drawn every time (seed). The drift is "
                     "applied to every localization.",
            ),
            ParamField(
                "exclude_discs_nm", "json", [], label="Excluded discs",
                help="[[x_nm, y_nm, radius_nm], ...]: localizations inside (fiducial "
                     "beads) are left out of the estimate, and corrected like the rest.",
            ),
            ParamField(
                "allow_over_budget", "bool", False, label="Run over the memory budget",
                help="Run although the memory estimate is over the comfortable budget "
                     "(the panel asks instead).",
            ),
            ParamField(
                "stage", "select", "run", label="Stage", options=STAGES,
                help="run corrects the drift; estimate only counts the pairs within "
                     "'Max drift' and the memory they need, fiducials only looks for "
                     "fiducial beads; both publish nothing (the panel's buttons).",
            ),
        )

    def __init__(self):
        self._logger = initLogger(self, tryInheritParent=False)
        #: The last pair count made, by the estimate stage or a run; what the
        #: panel reads after an estimate, and what a run reuses when it still
        #: fits the table, the radius and the input settings.
        self.last_estimate: PairEstimate | None = None
        #: The memory verdict that went with it (``None`` without ``psutil``).
        self.last_memory: MemoryEstimate | None = None
        #: The fiducial candidates the last ``fiducials`` stage found.
        self.last_fiducials: FiducialDetection | None = None
        # The rows of the last estimate, kept for the run that follows it
        # (linking group means twice would double the wait) and dropped then.
        self._estimate_input: tuple | None = None

    @property
    def applies_to(self) -> Callable[[ProcessingResult], bool]:
        return lambda result: isinstance(result, LocalizationResult)

    def check_inputs(self, results) -> tuple[bool, str]:
        """The usual gate, and then whether COMET is here to run at all."""
        ok, reason = super().check_inputs(results)
        if not ok:
            return ok, reason
        problem = comet_problem()
        if problem:
            return False, problem
        return True, ""

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        return CometParamWidget(parent, processor=self)

    # -- the stages -------------------------------------------------------

    def _detect_fiducials(self, result, settings: _Settings, progress) -> ProcessorOutput:
        locs = result.locs
        candidates = detect_fiducials(
            np.column_stack([locs.x_nm, locs.y_nm, locs.z_nm]),
            locs.frame,
            settings.max_drift_nm,
            progress=progress,
        )
        self.last_fiducials = FiducialDetection(
            getattr(result, "result_uid", None), len(locs), settings.max_drift_nm,
            tuple(candidates),
        )
        accepted = sum(candidate.status == "accepted" for candidate in candidates)
        print(
            f"{len(candidates)} fiducial candidate(s) within {settings.max_drift_nm:g} nm bins "
            f"({accepted} accepted, {len(candidates) - accepted} to review); "
            "nothing was corrected."
        )
        for candidate in candidates:
            print(f"  {candidate.describe()}")
        return ProcessorOutput(())

    def _input_for(self, result, settings: _Settings, progress) -> tuple[np.ndarray, dict]:
        """The rows to estimate from: the ones the estimate stage built, if still good."""
        key = (
            getattr(result, "result_uid", None), len(result.locs), settings.input_key,
        )
        cached = self._estimate_input
        if cached is not None and cached[0] == key and key[0] is not None:
            data, info = cached[1], cached[2]
        else:
            data, info = build_estimate_input(result.locs, settings, progress)
        self._estimate_input = (key, data, info) if settings.stage == "estimate" else None
        return data, info

    def apply(self, result: ProcessingResult, params: dict) -> ProcessingResult:
        if not isinstance(result, LocalizationResult):
            raise TypeError("COMET drift correction requires a LocalizationResult input")
        settings = read_params(params)

        locs = result.locs
        if len(locs) == 0:
            raise ValueError("Cannot estimate drift from an empty localization table")

        comet = _require_comet()
        mode = None if settings.backend == "auto" else settings.backend
        if mode is not None:
            available = list(comet.available_backends())
            if mode.removesuffix("_qc") not in available:
                raise RuntimeError(
                    f"COMET backend {mode!r} is not available on this machine; "
                    f"available: {', '.join(available)}"
                )

        # Every report is a cancellation checkpoint; COMET reports after every
        # cost-function evaluation, where a long run spends its time, so
        # Cancel lands within one. Each also moves the panel's bar.
        progress = ProgressReporter(
            tracker=RunProgress(settings.max_drift_nm, TARGET_SIGMA_NM), emit=report_progress
        )
        progress("preparing", {})

        if settings.stage == "fiducials":
            return self._detect_fiducials(result, settings, progress)

        # What COMET estimates from; it corrects its input array in place, so
        # this is never the result's own table.
        data, input_info = self._input_for(result, settings, progress)
        if input_info["rows_used"] != input_info["rows_total"]:
            print(describe_input(input_info, settings))

        # COMET's own safety check, done here so the panel sees it: the pair
        # count decides how long the run takes and whether it fits in memory,
        # and is known before the first optimizer step. The panel asks for it
        # on its own first (stage "estimate"), then for the run, which reuses
        # the count when the table, the radius and the input are the same.
        uid = getattr(result, "result_uid", None)
        estimate = self.last_estimate
        memory = self.last_memory
        if estimate is None or not estimate.matches(
            uid, len(locs), settings.max_drift_nm, settings.input_key
        ):
            progress("counting pairs", {})
            estimated_pairs = _estimate_pairs(comet, data[:, :3], settings.max_drift_nm)
            estimate = (
                None if estimated_pairs is None
                else PairEstimate(
                    uid, len(locs), settings.max_drift_nm, estimated_pairs, settings.input_key
                )
            )
            progress("memory estimate", {})
            memory = (
                None if estimate is None
                else estimate_memory(
                    estimate.pairs, len(data), total_rows=len(locs),
                    frame_count=int(locs.frame.max()) + 1,
                )
            )
            self.last_estimate, self.last_memory = estimate, memory
        if estimate is not None:
            print(f"Estimated pairs within {settings.max_drift_nm:g} nm: {estimate.pairs:,}")
            if memory is not None:
                print(_sentence(memory.describe()))
            if estimate.huge:
                warning = pair_warning(estimate.pairs)
                print(f"Warning: {warning}")
                self._logger.warning(warning)
        checkpoint()
        if settings.stage == "estimate":
            print("Pairs estimated; nothing was corrected.")
            return ProcessorOutput(())
        if estimate is not None and estimate.pairs == 0:
            raise ProcessorInputError(
                f"No two localizations lie within {settings.max_drift_nm:g} nm of each "
                "other: increase the max drift, keep more localizations or use a "
                "larger region"
            )
        if memory is not None and not memory.fits and not settings.allow_over_budget:
            raise ProcessorInputError(over_budget_message(memory, settings.keep_percent))
        estimated_pairs = None if estimate is None else estimate.pairs

        def comet_progress(stage, info=None):
            # COMET's "apply" is about the rows it estimated from; the
            # correction that counts is ours, of every row, reported below.
            if stage == "apply":
                checkpoint()
            else:
                progress(stage, info)

        # What is not passed is COMET's own default: the initial kernel width
        # (max drift / 3), boxcar_width 1 (no smoothing), cubic interpolation.
        _drift, details = comet.comet_run_kd(
            data,
            segmentation_mode=WINDOW_MODES[settings.window_mode],
            segmentation_var=settings.window_size,
            max_drift_nm=settings.max_drift_nm,
            target_sigma_nm=TARGET_SIGMA_NM,
            max_locs_per_segment=settings.max_locs_per_window,
            mode=mode,
            return_details=True,
            progress=comet_progress,
            random_state=settings.seed,
        )

        # The window drifts are the drift; the per-frame curve and the
        # correction of every row (not only the ones estimated from) are
        # evaluated from them, exactly as COMET interpolates them. COMET's
        # own reference is kept (the acquisition's centre), hence anchor 0.
        knots = np.asarray(details.knot_frames, dtype=np.float64)
        knot_drift = np.asarray(details.knot_drift_nm, dtype=np.float64)
        valid = np.isfinite(knots) & np.isfinite(knot_drift).all(axis=1)
        if np.count_nonzero(valid) < 2:
            raise RuntimeError(
                "COMET left fewer than two usable windows; use smaller windows or "
                "a backend without quality control"
            )
        frame_min, frame_max = int(locs.frame.min()), int(locs.frame.max())
        segmentation = getattr(details, "segmentation", None)
        n_windows = int(getattr(segmentation, "n_segments", len(knots)))
        seed_used = 0 if settings.seed is None else settings.seed
        model = DriftModel(
            knots[valid],
            knot_drift[valid],
            frame_range=(
                min(float(frame_min), float(knots[valid][0])),
                max(float(frame_max), float(knots[valid][-1])),
            ),
            anchor_nm=np.zeros(3),
            provenance={
                "source": "ImSwitch2",
                "method": "comet",
                "comet_version": str(comet.__version__),
                "parameters": {
                    "window_mode": settings.window_mode,
                    "window": settings.window_size,
                    "max_drift_nm": settings.max_drift_nm,
                    "target_sigma_nm": TARGET_SIGMA_NM,
                    "input_mode": settings.input_mode,
                    "keep_percent": settings.keep_percent,
                    "seed": seed_used,
                },
                "pairs": int(details.n_pairs),
                "backend": str(details.backend),
                "windows": n_windows,
                "result": str(result.name),
            },
        )
        progress("apply", {"n_locs": len(locs)})
        table = correct_localizations(locs, model)

        # The trace starts where the data does, like smlm-drift's. Unlike
        # smlm-drift's, it is referenced to the acquisition's centre, not its
        # first window.
        frames, drift = model.per_frame(frame_min, frame_max)
        is_3d = result.dims == "3D"
        extremes = [abs(drift[:, 0]).max(), abs(drift[:, 1]).max()]
        if is_3d:
            extremes.append(abs(drift[:, 2]).max())

        metadata = {
            **result.metadata,
            "drift_method": "comet",
            "drift_params": dict(params),
            "drift_target_sigma_nm": TARGET_SIGMA_NM,
            "drift_backend": str(details.backend),
            "drift_windows": n_windows,
            "drift_pairs": int(details.n_pairs),
            "drift_pairs_estimated": estimated_pairs,
            "drift_sigma_accepted_nm": (
                None if details.sigma_accepted_nm is None else float(details.sigma_accepted_nm)
            ),
            "drift_auto_downsampled": bool(details.auto_downsampled),
            "drift_timings_s": {str(k): float(v) for k, v in details.timings_s.items()},
            "drift_max_nm": float(max(extremes)),
            "drift_input_mode": settings.input_mode,
            "drift_input_rows": int(input_info["rows_used"]),
            "drift_input_groups": input_info["groups"],
            "drift_excluded_rows": int(input_info["rows_excluded"]),
            "drift_exclude_discs_nm": [list(disc) for disc in settings.discs],
            "drift_keep_percent": float(settings.keep_percent),
            "drift_seed": seed_used,
            "drift_memory_gb": None if memory is None else float(memory.additional_gb),
            "drift_memory_verdict": None if memory is None else memory.verdict,
            "comet_version": str(comet.__version__),
        }
        progress("done", {})
        return DriftCorrectedLocalizationResult(
            name=f"{result.name} (COMET drift-corrected)",
            locs=table,
            drift_frames=frames,
            drift_x_nm=drift[:, 0],
            drift_y_nm=drift[:, 1],
            drift_z_nm=drift[:, 2] if is_3d else None,
            drift_model=model,
            pixel_size_nm=result.pixel_size_nm,
            z_step_nm=result.z_step_nm,
            dims=result.dims,
            source_name=result.source_name,
            source_shape=result.source_shape,
            preview_pixel_size_nm=result.preview_pixel_size_requested_nm,
            metadata=metadata,
        )


def _sentence(text: str) -> str:
    """``text`` with its first letter raised and the rest left alone (``GB`` stays)."""
    return text[:1].upper() + text[1:]


def describe_input(info: dict, settings: _Settings) -> str:
    """One line: what of the table the drift is estimated from."""
    parts = []
    if info.get("rows_excluded"):
        parts.append(
            f"{info['rows_excluded']:,} inside {len(settings.discs)} excluded disc(s) left out"
        )
    if info.get("groups") is not None:
        parts.append(f"{info['groups']:,} group means")
    if settings.keep_percent < 100:
        parts.append(f"a random {settings.keep_percent:g} % kept")
    detail = f" ({'; '.join(parts)})" if parts else ""
    return (
        f"Estimating from {info['rows_used']:,} of {info['rows_total']:,} localizations"
        f"{detail}; the drift is applied to all of them."
    )


def over_budget_message(memory: MemoryEstimate, keep_percent: float = 100.0) -> str:
    """Why a run was refused for memory, and the ways out."""
    text = _sentence(memory.describe())
    suggestion = memory.suggested_keep_percent(keep_percent)
    return (
        f"{text}. Lower 'Keep localizations' (about {suggestion} % should fit), reduce "
        "the max drift or estimate from group means; or run anyway "
        "(allow_over_budget), at the risk of the system stopping ImSwitch2 when "
        "memory runs out."
    )


class CometParamWidget(QtWidgets.QWidget):
    """The COMET panel: whether it can run at all, then its settings.

    Built with the package looked for, so a missing or broken install is
    said on the spot, with the install line ready to copy, and the controls
    are off until **Check again** finds it.

    The panel's button does two things in turn. It says **Estimate pairs**
    until the pairs within *Max drift* have been counted for the current
    table and input settings; that run publishes nothing and leaves the
    count and the memory it needs in the panel. Then it says **Run COMET**;
    over the comfortable memory budget the click asks first
    (:meth:`confirm_run`). Changing the table, *Max drift* or what the
    drift is estimated from puts it back to the estimate.

    **Detect** in the *Fiducials* section is a third kind of run (stage
    ``fiducials``): it lists the beads COMET's fiducial finder proposes, and
    the ticked ones are left out of the estimate.
    """

    sigRunStateChanged = QtCore.Signal()
    """Whether a run is possible, or what it does, changed; the panel re-decides its Run button."""

    sigStageRunRequested = QtCore.Signal()
    """A button of this widget asks for a run of the stage it stands for (Detect)."""

    def __init__(self, parent: QtWidgets.QWidget | None = None, processor=None):
        super().__init__(parent)
        self._processor = processor
        self._result = None
        self._estimate: PairEstimate | None = None
        self._memory: MemoryEstimate | None = None
        self._overBudgetAccepted = False
        self._pendingStage: str | None = None
        self._runningStage: str | None = None
        self._lastCorrected = None
        #: Asks the over-budget question; a test puts its own answer here.
        self.ask = self._askInDialog
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.availabilityBox = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(self.availabilityBox)
        box.setContentsMargins(0, 0, 0, 0)
        self.problemLabel = QtWidgets.QLabel("")
        self.problemLabel.setWordWrap(True)
        self.problemLabel.setStyleSheet("font-weight: bold;")
        self.installEdit = QtWidgets.QLineEdit(INSTALL_HINT)
        self.installEdit.setReadOnly(True)
        self.installEdit.setToolTip(
            "Run this in a terminal with the ImSwitch2 environment active, "
            "then press Check again"
        )
        self.recheckButton = QtWidgets.QPushButton("Check again")
        self.recheckButton.setToolTip("Look for the package again without restarting")
        self.recheckButton.clicked.connect(self.recheck)
        box.addWidget(self.problemLabel)
        box.addWidget(self.installEdit)
        box.addWidget(self.recheckButton)
        layout.addWidget(self.availabilityBox)

        self.form = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(self.form)
        form.setContentsMargins(0, 0, 0, 0)

        self.modeCombo = QtWidgets.QComboBox()
        for key, label in _WINDOW_MODE_LABELS.items():
            self.modeCombo.addItem(label, key)
        self.modeCombo.setToolTip("What 'Window size' counts")
        form.addRow("Window mode:", self.modeCombo)

        self.sizeSpin = QtWidgets.QSpinBox()
        self.sizeSpin.setRange(1, 1_000_000_000)
        self.sizeSpin.setValue(DEFAULT_WINDOW_SIZE)
        self.sizeSpin.setToolTip(
            "Localizations per window, frames per window or the number of windows, "
            "by 'Window mode'. Enough windows to resolve the drift, enough "
            "localizations per window to constrain it. napari-storm defaults to "
            "60 localizations per window."
        )
        form.addRow("Window size:", self.sizeSpin)

        self.driftSpin = QtWidgets.QDoubleSpinBox()
        self.driftSpin.setRange(1.0, 1_000_000.0)
        self.driftSpin.setDecimals(1)
        self.driftSpin.setValue(300.0)
        self.driftSpin.setSuffix(" nm")
        self.driftSpin.setToolTip(
            "Largest drift expected over the acquisition; also the "
            "neighbour-search radius (COMET default 300 nm). The refinement "
            "starts from a kernel a third as wide."
        )
        self.driftSpin.valueChanged.connect(self._invalidateEstimate)
        form.addRow("Max drift:", self.driftSpin)

        self.backendCombo = QtWidgets.QComboBox()
        self.backendCombo.addItems(list(BACKENDS))
        self.backendCombo.setToolTip(
            "auto = the fastest COMET finds on this machine; a backend that is "
            "not available is refused at run time"
        )
        form.addRow("Backend:", self.backendCombo)

        self.inputCombo = QtWidgets.QComboBox()
        for key, label in _INPUT_MODE_LABELS.items():
            self.inputCombo.addItem(label, key)
        self.inputCombo.setToolTip(
            "What the drift is estimated from: every localization, or one mean "
            "position per linked emitter, which counts a slowly blinking emitter "
            "once. The drift is applied to every localization either way."
        )
        self.inputCombo.currentIndexChanged.connect(self._inputModeChanged)
        form.addRow("Input:", self.inputCombo)

        self.groupRow = QtWidgets.QWidget()
        groupRow = QtWidgets.QHBoxLayout(self.groupRow)
        groupRow.setContentsMargins(0, 0, 0, 0)
        self.groupRadiusSpin = QtWidgets.QDoubleSpinBox()
        self.groupRadiusSpin.setRange(0.1, 100000.0)
        self.groupRadiusSpin.setValue(DEFAULT_GROUP_RADIUS_NM)
        self.groupRadiusSpin.setSuffix(" nm")
        self.groupRadiusSpin.setToolTip("Link radius of a group, as in SMLM group/link")
        self.groupRadiusSpin.valueChanged.connect(self._invalidateEstimate)
        self.groupDarkSpin = QtWidgets.QSpinBox()
        self.groupDarkSpin.setRange(0, 1000)
        self.groupDarkSpin.setValue(0)
        self.groupDarkSpin.setToolTip("Frames an emitter may stay dark within one group")
        self.groupDarkSpin.valueChanged.connect(self._invalidateEstimate)
        groupRow.addWidget(self.groupRadiusSpin, 1)
        groupRow.addWidget(QtWidgets.QLabel("dark frames:"))
        groupRow.addWidget(self.groupDarkSpin)
        self.groupLabel = QtWidgets.QLabel("Group radius:")
        form.addRow(self.groupLabel, self.groupRow)

        keepRow = QtWidgets.QWidget()
        keepLayout = QtWidgets.QHBoxLayout(keepRow)
        keepLayout.setContentsMargins(0, 0, 0, 0)
        self.keepSlider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.keepSlider.setRange(1, 100)
        self.keepSlider.setValue(100)
        self.keepSlider.setToolTip(
            "Random share of the input the drift is estimated from. The pairs, "
            "and with them memory and time, fall with its square; the same share "
            "is drawn every time. The drift is applied to every localization."
        )
        self.keepLabel = QtWidgets.QLabel("100 %")
        self.keepLabel.setMinimumWidth(44)
        self.keepSlider.valueChanged.connect(self._keepChanged)
        keepLayout.addWidget(self.keepSlider, 1)
        keepLayout.addWidget(self.keepLabel)
        form.addRow("Keep localizations:", keepRow)
        layout.addWidget(self.form)

        # Fiducials: folded away until asked for.
        self.fiducialToggle = QtWidgets.QToolButton()
        self.fiducialToggle.setText("Fiducials")
        self.fiducialToggle.setCheckable(True)
        self.fiducialToggle.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        self.fiducialToggle.setArrowType(QtCore.Qt.RightArrow)
        self.fiducialToggle.setStyleSheet("QToolButton { border: none; }")
        self.fiducialToggle.setToolTip(
            "Fiducial beads dominate the pair count and can bias the estimate: "
            "find them and leave them out of it"
        )
        self.fiducialToggle.toggled.connect(self._fiducialsToggled)
        layout.addWidget(self.fiducialToggle)
        self.fiducialBox = QtWidgets.QWidget()
        fiducials = QtWidgets.QVBoxLayout(self.fiducialBox)
        fiducials.setContentsMargins(0, 0, 0, 0)
        self.detectButton = QtWidgets.QPushButton("Detect")
        self.detectButton.setToolTip(
            "Look for fiducial beads in the current table (COMET's fiducial "
            "finder, at the max drift). Nothing is corrected."
        )
        self.detectButton.clicked.connect(self._requestDetection)
        self.fiducialList = QtWidgets.QListWidget()
        self.fiducialList.setFixedHeight(84)
        self.fiducialList.setToolTip(
            "Centre, radius and localization count of each candidate. Ticked "
            "ones are left out of the drift estimate; every localization, "
            "theirs included, is corrected."
        )
        self.fiducialList.itemChanged.connect(self._invalidateEstimate)
        fiducials.addWidget(self.detectButton)
        fiducials.addWidget(self.fiducialList)
        self.fiducialBox.setVisible(False)
        layout.addWidget(self.fiducialBox)

        self.memoryLabel = QtWidgets.QLabel("")
        self.memoryLabel.setWordWrap(True)
        self.memoryLabel.setVisible(False)
        layout.addWidget(self.memoryLabel)

        # What COMET reports while it runs: the pair estimate and its
        # warning, the windows, the pairs found, each optimizer step.
        self.logView = QtWidgets.QPlainTextEdit()
        self.logView.setReadOnly(True)
        self.logView.setMaximumBlockCount(2000)
        self.logView.setFixedHeight(110)
        self.logView.setPlaceholderText("COMET's progress appears here while it runs.")
        self.logView.setToolTip("What COMET reports while it runs")
        layout.addWidget(self.logView)

        self.statusLabel = QtWidgets.QLabel("")
        self.statusLabel.setWordWrap(True)
        layout.addWidget(self.statusLabel)

        self.saveDriftButton = QtWidgets.QPushButton("Save drift…")
        self.saveDriftButton.setToolTip(
            "Write the drift of the selected drift-corrected result (or of the "
            "last run) to a file: napari-storm drift HDF5 or Picasso drift text. "
            "'Apply drift from…' applies it to another table."
        )
        self.saveDriftButton.setEnabled(False)
        self.saveDriftButton.clicked.connect(self.saveDrift)
        layout.addWidget(self.saveDriftButton)

        self._inputModeChanged()
        self._problem = ""
        self._showProblem(comet_problem())

    @property
    def problem(self) -> str:
        """Why COMET cannot run, as last checked, or ``""``."""
        return self._problem

    def _showProblem(self, problem: str) -> None:
        self._problem = problem
        self.problemLabel.setText(problem)
        self.availabilityBox.setVisible(bool(problem))
        self.form.setEnabled(not problem)
        self.detectButton.setEnabled(not problem)

    def recheck(self) -> None:
        """Look for the package again; tell the panel if the answer changed."""
        before = self._problem
        self._showProblem(recheck_comet())
        if self._problem:
            self.statusLabel.setText("Checked again: still not importable.")
        elif before:
            self.statusLabel.setText("COMET found.")
        if bool(before) != bool(self._problem):
            self.sigRunStateChanged.emit()

    # -- what the drift is estimated from -----------------------------------

    def _inputModeChanged(self, *_args) -> None:
        groups = self.inputCombo.currentData() == "groups"
        self.groupLabel.setVisible(groups)
        self.groupRow.setVisible(groups)
        self._invalidateEstimate()

    def _keepChanged(self, value: int) -> None:
        self.keepLabel.setText(f"{int(value)} %")
        self._invalidateEstimate()

    def _fiducialsToggled(self, shown: bool) -> None:
        self.fiducialToggle.setArrowType(QtCore.Qt.DownArrow if shown else QtCore.Qt.RightArrow)
        self.fiducialBox.setVisible(bool(shown))

    def _requestDetection(self) -> None:
        """Detect: one run of the ``fiducials`` stage, off the GUI thread like any run."""
        self._pendingStage = "fiducials"
        try:
            self.sigStageRunRequested.emit()
        finally:
            # A run that was not started (no input, one already going) must
            # not leave the next press of the main button detecting.
            self._pendingStage = None

    def setFiducials(self, candidates) -> None:
        """List ``candidates`` (accepted ones ticked), replacing the list."""
        self.fiducialList.blockSignals(True)
        self.fiducialList.clear()
        for candidate in candidates:
            item = QtWidgets.QListWidgetItem(candidate.describe())
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(
                QtCore.Qt.Checked if candidate.status == "accepted" else QtCore.Qt.Unchecked
            )
            item.setData(QtCore.Qt.UserRole, candidate.disc)
            self.fiducialList.addItem(item)
        self.fiducialList.blockSignals(False)
        self._invalidateEstimate()

    def excluded_discs(self) -> list:
        """``[[x_nm, y_nm, radius_nm], ...]`` of the ticked candidates."""
        discs = []
        for row in range(self.fiducialList.count()):
            item = self.fiducialList.item(row)
            if item.checkState() == QtCore.Qt.Checked:
                discs.append([float(v) for v in item.data(QtCore.Qt.UserRole)])
        return discs

    def _takeFiducials(self) -> None:
        detection = getattr(self._processor, "last_fiducials", None)
        if detection is None or self._result is None:
            return
        if not detection.matches(
            getattr(self._result, "result_uid", None), len(getattr(self._result, "locs", ()))
        ):
            return
        self.setFiducials(detection.candidates)
        if not self.fiducialToggle.isChecked():
            self.fiducialToggle.setChecked(True)
        count = len(detection.candidates)
        self.statusLabel.setText(
            f"{count} fiducial candidate(s); the ticked ones are left out of the estimate."
            if count else "No fiducial candidates found."
        )

    # -- the stages -------------------------------------------------------

    def setResult(self, result, rois=()) -> None:
        """The table the next run is about; a count made for another is void."""
        if result is not self._result:
            self._result = result
            self.fiducialList.blockSignals(True)
            self.fiducialList.clear()
            self.fiducialList.blockSignals(False)
            self._invalidateEstimate()
        self._refreshSaveDrift()

    @property
    def estimate(self) -> PairEstimate | None:
        """The pair count of the current table at the current settings, if made."""
        return self._estimate

    @property
    def memory(self) -> MemoryEstimate | None:
        """The memory verdict that came with :attr:`estimate` (``None`` without psutil)."""
        return self._memory

    def stage(self) -> str:
        if self._pendingStage:
            return self._pendingStage
        return "run" if self._estimate is not None else "estimate"

    def run_label(self) -> str:
        return "Run COMET" if self._estimate is not None else "Estimate pairs"

    def no_results_status(self) -> str:
        if self._runningStage == "fiducials":
            return "Fiducials detected. Tick the ones to leave out of the estimate."
        if self._estimate is None:
            return ""
        return "Pairs estimated. Press Run COMET to correct the drift."

    def _invalidateEstimate(self, *_args) -> None:
        self._overBudgetAccepted = False
        if self._estimate is None:
            return
        self._estimate = None
        self._memory = None
        self.memoryLabel.setVisible(False)
        self.statusLabel.setText("")
        self.sigRunStateChanged.emit()

    def _takeEstimate(self) -> None:
        """Adopt the count the estimate stage left on the processor, if it is ours."""
        estimate = getattr(self._processor, "last_estimate", None)
        if estimate is None or self._result is None:
            return
        if not estimate.matches(
            getattr(self._result, "result_uid", None),
            len(getattr(self._result, "locs", ())),
            self.driftSpin.value(),
            estimate_input_key(self.get_values()),
        ):
            return
        self._estimate = estimate
        self._memory = getattr(self._processor, "last_memory", None)
        text = f"{estimate.pairs:,} pairs within {estimate.max_drift_nm:g} nm."
        if estimate.huge:
            text += f" Warning: {pair_warning(estimate.pairs)}"
        self.statusLabel.setText(text)
        self._showMemory()
        self.sigRunStateChanged.emit()

    def _showMemory(self) -> None:
        memory = self._memory
        self.memoryLabel.setVisible(memory is not None)
        if memory is None:
            return
        text = _sentence(memory.describe()) + "."
        if not memory.fits:
            suggestion = memory.suggested_keep_percent(self.keepSlider.value())
            text += (
                f" Keeping about {suggestion} % of the localizations should fit; "
                "Run COMET asks before going ahead."
            )
        self.memoryLabel.setText(text)
        self.memoryLabel.setStyleSheet("" if memory.fits else "font-weight: bold;")

    def confirm_run(self) -> bool:
        """Asked by the panel before a run is started: over budget, ask first.

        Only the run itself is in question; an estimate or a detection
        costs little. An answer of yes holds until the estimate is void.
        """
        if self._pendingStage or self._estimate is None:
            return True
        memory = self._memory
        if memory is None or memory.fits or self._overBudgetAccepted:
            return True
        if self.ask(
            f"{_sentence(memory.describe())}.\n\nRun anyway? ImSwitch2 could be "
            "stopped by the system if memory runs out."
        ):
            self._overBudgetAccepted = True
            return True
        self.statusLabel.setText("Not run: over the memory budget.")
        return False

    def _askInDialog(self, text: str) -> bool:
        answer = QtWidgets.QMessageBox.question(self, "Memory", text)
        return answer == QtWidgets.QMessageBox.Yes

    # -- the parameter contract -------------------------------------------

    def get_values(self) -> dict:
        return {
            "window_mode": str(self.modeCombo.currentData()),
            "window_size": int(self.sizeSpin.value()),
            "max_drift_nm": float(self.driftSpin.value()),
            "backend": str(self.backendCombo.currentText()),
            "input_mode": str(self.inputCombo.currentData()),
            "group_radius_nm": float(self.groupRadiusSpin.value()),
            "group_dark_frames": int(self.groupDarkSpin.value()),
            "keep_percent": int(self.keepSlider.value()),
            "exclude_discs_nm": self.excluded_discs(),
            "allow_over_budget": bool(self._overBudgetAccepted),
            "stage": self.stage(),
        }

    def before_run(self) -> None:
        self.logView.clear()
        self._runningStage = self.stage()
        if self._runningStage == "fiducials":
            self.statusLabel.setText("Looking for fiducial beads…")
        elif self._runningStage == "estimate":
            self.statusLabel.setText("Counting the pairs within the max drift…")
        else:
            self.statusLabel.setText(
                "Running COMET… (the first CPU run also compiles its kernel)"
            )

    def output_appended(self, text: str) -> None:
        """A piece of what the run printed, as it is printed."""
        cursor = self.logView.textCursor()
        cursor.movePosition(cursor.End)
        cursor.insertText(str(text))
        self.logView.setTextCursor(cursor)
        self.logView.ensureCursorVisible()

    def after_run(self, results, failures) -> None:
        stage = self._runningStage
        if failures:
            self._runningStage = None
            self.statusLabel.setText(f"Failed: {failures[0][1]}")
            return
        if not results:
            if stage == "fiducials":
                self.statusLabel.setText("")
                self._takeFiducials()
            else:
                # The estimate stage ended: the count is on the processor.
                self.statusLabel.setText("")
                self._takeEstimate()
            return
        self._runningStage = None
        self._lastCorrected = results[0]
        self._refreshSaveDrift()
        self.statusLabel.setText(summarize_run(getattr(results[0], "metadata", {}) or {}))

    # -- the drift as a file ------------------------------------------------

    def drift_result(self):
        """The result whose drift **Save drift…** writes: the selected one, else the last run's."""
        for candidate in (self._result, self._lastCorrected):
            if isinstance(candidate, DriftCorrectedLocalizationResult):
                return candidate
        return None

    def _refreshSaveDrift(self) -> None:
        self.saveDriftButton.setEnabled(self.drift_result() is not None)

    def saveDrift(self) -> None:
        result = self.drift_result()
        if result is None:
            return
        message = ask_and_save_drift(self, result)
        if message:
            self.statusLabel.setText(message)


def pair_warning(estimated_pairs: int) -> str:
    """What a pair count above :data:`PAIR_WARNING_THRESHOLD` means for the run."""
    return (
        f"{estimated_pairs:,} pairs is very many (above {PAIR_WARNING_THRESHOLD:,}): "
        f"the run will be slow and may run out of memory, in which case COMET caps "
        f"the localizations per window by itself and starts again. A smaller max "
        f"drift, or a cap set from a workflow (max_locs_per_window), brings the "
        f"count down."
    )


def summarize_run(metadata: dict) -> str:
    """One line for the panel: what backend ran, over what, how long."""
    if metadata.get("drift_method") != "comet":
        return ""
    seconds = sum(metadata.get("drift_timings_s", {}).values())
    parts = [
        f"{metadata.get('drift_backend', '?')} backend",
        f"{metadata.get('drift_windows', '?')} windows",
        f"{metadata.get('drift_pairs', '?')} pairs",
        f"max drift {metadata.get('drift_max_nm', float('nan')):.1f} nm",
        f"{seconds:.1f} s",
    ]
    if metadata.get("drift_auto_downsampled"):
        parts.append("windows were capped to fit in memory")
    rows = metadata.get("drift_input_rows")
    if rows is not None and (
        metadata.get("drift_keep_percent", 100) < 100
        or metadata.get("drift_input_mode", "localizations") != "localizations"
        or metadata.get("drift_excluded_rows")
    ):
        what = "group means" if metadata.get("drift_input_mode") == "groups" else "localizations"
        parts.append(f"estimated from {int(rows):,} {what}")
    return ", ".join(parts)


__all__ = [
    "BACKENDS",
    "DEFAULT_WINDOW_MODE",
    "DEFAULT_WINDOW_SIZE",
    "DEFAULT_INPUT_KEY",
    "FiducialDetection",
    "INPUT_MODES",
    "INSTALL_HINT",
    "PAIR_WARNING_THRESHOLD",
    "STAGES",
    "PairEstimate",
    "build_estimate_input",
    "describe_input",
    "estimate_input_key",
    "over_budget_message",
    "read_params",
    "TARGET_SIGMA_NM",
    "WINDOW_MODES",
    "CometParamWidget",
    "ProgressReporter",
    "SmlmCometDriftProcessor",
    "comet_installed",
    "comet_problem",
    "pair_warning",
    "recheck_comet",
    "summarize_run",
]
