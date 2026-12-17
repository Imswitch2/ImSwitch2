"""SMLM localizer reconstructor.

Iterates a blinking stack frame-by-frame, running the pure-function
``detect_spots`` + ``fit_spots`` core, and concatenates the per-frame fits into
a canonical :class:`LocalizationResult`. Reference-quality (unvectorized); a
throughput implementation can later replace ``detection``/``fitting`` behind
the same contract.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Iterator

import numpy as np
from qtpy import QtWidgets

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.acquisition_layout import (
    PAYLOAD_DETECTOR_FRAME_STREAM,
    iter_recorded_coordinates,
)
from imswitch.improcess.model.core_dims import WHOLE_INPUT
from imswitch.improcess.model.localization_result import LocalizationResult
from imswitch.improcess.model.localization_schema import localizations_from_columns
from imswitch.improcess.model.param_spec import ParamField
from imswitch.improcess.reconstructors.base import DetectionPreview, StreamingReconstructor

from .detection import detect_spots
from .fitting import fit_spots
from .params_widget import SmlmParamsWidget
from .precision import localization_precision_nm

#: Bin size (nm) of the histogram a fresh localization result is first shown
#: as, unless the parameters say otherwise.
DEFAULT_PREVIEW_PIXEL_SIZE_NM = 10.0

#: Share of a batch run's progress bar given to reading the frames; the
#: frame-by-frame localization owns the rest, because that is where the time
#: goes.
_LOAD_SHARE = 0.05
#: At most this many progress updates per run, so a long movie does not send
#: one signal per frame.
_PROGRESS_STEPS = 200

#: Loop kinds that advance a chronological frame stream, which is what SMLM
#: localizes. Every other kind is a second physical dimension, and flattening
#: it into the frame index mixes unrelated states into one blinking trace.
FRAME_LOOP_KINDS = frozenset({"time", "repeat", "frame"})

_UNIT_TO_NM = {"nm": 1.0, "um": 1000.0, "µm": 1000.0, "micron": 1000.0, "mm": 1e6}


class AnisotropicPixelSize(ValueError):
    """The source declares a different pitch along Y than along X."""

    def __init__(self, y_nm: float, x_nm: float):
        self.y_nm = float(y_nm)
        self.x_nm = float(x_nm)
        super().__init__(
            f"This recording is calibrated {self.y_nm:g} nm along Y and "
            f"{self.x_nm:g} nm along X. SMLM localizes in one pixel pitch, so "
            f"applying either would scale the other axis wrongly -- every Y "
            f"coordinate and sigma would be reported in X's units. Enter a "
            f"pixel size explicitly if one of them is right, or resample the "
            f"stack to square pixels."
        )


def source_pixel_sizes_nm(data_obj: Any) -> tuple[float, float] | None:
    """``(y, x)`` pixel pitch in nm from the source's calibration, or ``None``."""
    labels = list(getattr(data_obj, "axis_labels", None) or [])
    scales = list(getattr(data_obj, "axis_scales", None) or [])
    factor = _UNIT_TO_NM.get(str(getattr(data_obj, "scale_unit", "") or "").lower())
    if factor is None:
        return None

    def pitch(axis: str) -> float | None:
        if axis not in labels:
            return None
        index = labels.index(axis)
        if index >= len(scales):
            return None
        try:
            value = float(scales[index])
        except (TypeError, ValueError):
            return None
        return value * factor if value > 0 else None

    x_nm = pitch("X")
    if x_nm is None:
        return None
    # An absent Y calibration is not evidence of a square pixel, but it is the
    # only reading available, so X stands for both and the caller is none the
    # wiser -- which is what the source itself says.
    return (pitch("Y") or x_nm), x_nm


def source_pixel_size_nm(data_obj: Any) -> float | None:
    """The camera's pixel pitch in nm, when one number describes both axes.

    Reading X alone and using it for both axes reported every Y coordinate and
    every Y sigma in X's units on an anisotropically calibrated recording --
    silently, since the number looked perfectly ordinary. Anisotropy is
    refused rather than averaged or picked from: which axis is right is a
    question about the microscope, not about this file.
    """
    sizes = source_pixel_sizes_nm(data_obj)
    if sizes is None:
        return None
    y_nm, x_nm = sizes
    if abs(y_nm - x_nm) > 1e-6 * max(y_nm, x_nm):
        raise AnisotropicPixelSize(y_nm, x_nm)
    return x_nm


def resolve_pixel_size_nm(data_obj: Any, params: dict) -> tuple[float, dict]:
    """``(nm, how it was decided)``: the one place that decides which pixel size
    an SMLM run localizes with. The parameter panel calls this too, so what it
    shows is what runs.

    A pixel size written in ``params`` (typed under "Enter below", or in a
    workflow step) is used as written; where the recording declares a
    different one, that is recorded as ``pixel_size_nm_file``. Left out, the
    recording's own calibration is used, and a recording that declares none
    gets 1 nm (coordinates in camera pixels), marked ``pixel_size_assumed``.
    An anisotropic calibration is refused unless a pixel size is written.
    """
    manual = params.get("pixel_size_nm")
    manual = float(manual) if manual else None
    try:
        recorded = source_pixel_size_nm(data_obj)
    except AnisotropicPixelSize:
        # A pixel size the user typed is a deliberate answer to exactly
        # this question, so it settles it. Without one there is nothing to
        # localize with, and guessing an axis would be the silent wrong
        # answer this refusal exists to prevent.
        if manual is None:
            raise
        return manual, {"pixel_size_source": "manual-anisotropic-source"}
    if manual is not None:
        calibration = {"pixel_size_source": "manual"}
        if recorded is not None and abs(manual - recorded) > 1e-9:
            calibration["pixel_size_nm_file"] = recorded
        return manual, calibration
    if recorded is not None:
        return recorded, {"pixel_size_source": "source"}
    return 1.0, {"pixel_size_source": "assumed", "pixel_size_assumed": True}


def non_frame_loops(layout: Any) -> tuple:
    """Acquisition loops that are not a chronological frame axis."""
    if layout is None or layout.payload_kind != PAYLOAD_DETECTOR_FRAME_STREAM:
        return ()
    return tuple(
        loop for loop in layout.event_loops if loop.kind not in FRAME_LOOP_KINDS
    )


def frame_indices_for_selection(layout: Any, selection: dict) -> list[int]:
    """Stored-frame indices whose coordinates match ``selection``."""
    return [
        index
        for index, coordinates in enumerate(iter_recorded_coordinates(layout))
        if all(coordinates.get(loop_id) == value for loop_id, value in selection.items())
    ]

if TYPE_CHECKING:
    from imswitch.improcess.model import DataObj


def preview_pixel_size_nm(params: dict) -> float:
    """The preview bin size a run asked for; the default when it did not."""
    value = params.get("preview_pixel_size_nm")
    try:
        number = float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        number = 0.0
    return number if number > 0 else DEFAULT_PREVIEW_PIXEL_SIZE_NM


def iter_frames(data: np.ndarray) -> Iterator[tuple[int, np.ndarray]]:
    """Yield ``(frame_index, 2D frame)`` from an N-d stack.

    The last two axes are treated as ``(Y, X)``; all leading axes are
    flattened into a single frame index. A bare 2D array is one frame.
    """
    array = np.asarray(data)
    if array.ndim < 2:
        raise ValueError(f"SMLM data must be at least 2D, got ndim={array.ndim}")
    if array.ndim == 2:
        yield 0, array
        return
    height, width = array.shape[-2:]
    flat = array.reshape(-1, height, width)
    for index in range(flat.shape[0]):
        yield index, flat[index]


def localize_stack(
    data: np.ndarray,
    *,
    threshold: float,
    roi: int = 7,
    sigma: float = 1.0,
    method: str = "gausslq",
    pixel_size_nm: float = 1.0,
    on_frame: Callable[[int, int, int], None] | None = None,
) -> np.recarray:
    """Localize a whole stack into a canonical (nm) localization recarray.

    Pure function over an ndarray; used by both the batch reconstructor and
    the streaming session so their outputs are identical.

    ``on_frame(done, total, localizations)`` is called after every frame with
    the number of frames finished, the number in the stack and the
    localizations found so far. An exception it raises ends the run, which is
    how a caller cancels.
    """
    array = np.asarray(data)
    total_frames = 1 if array.ndim <= 2 else int(np.prod(array.shape[:-2]))
    frames: list[int] = []
    xs: list[float] = []
    ys: list[float] = []
    sxs: list[float] = []
    sys: list[float] = []
    photons: list[float] = []
    backgrounds: list[float] = []

    for frame_index, frame in iter_frames(array):
        coords = detect_spots(frame, threshold=threshold, roi=roi, sigma=sigma)
        for fit in fit_spots(frame, coords, roi=roi, method=method):
            frames.append(frame_index)
            xs.append(fit["x"])
            ys.append(fit["y"])
            sxs.append(fit["sigma_x"])
            sys.append(fit["sigma_y"])
            photons.append(fit["intensity"])
            backgrounds.append(fit.get("background", 0.0))
        if on_frame is not None:
            on_frame(frame_index + 1, total_frames, len(frames))

    if not frames:
        from imswitch.improcess.model.localization_schema import empty_localizations

        return empty_localizations(0)

    sigma_x_nm = np.asarray(sxs, dtype=np.float32) * pixel_size_nm
    sigma_y_nm = np.asarray(sys, dtype=np.float32) * pixel_size_nm
    photon_counts = np.asarray(photons, dtype=np.float32)
    background = np.asarray(backgrounds, dtype=np.float32)

    # Precision per axis, from that axis's own fitted width. gausslq gives an
    # elliptical second moment, so lp_x and lp_y genuinely differ; the MLE
    # branch fits one symmetric sigma, so they come out equal.
    lp_kwargs = {"pixel_size_nm": pixel_size_nm, "background": background}
    return localizations_from_columns(
        {
            "frame": np.asarray(frames, dtype=np.int32),
            "x_nm": np.asarray(xs, dtype=np.float32) * pixel_size_nm,
            "y_nm": np.asarray(ys, dtype=np.float32) * pixel_size_nm,
            "sigma_x_nm": sigma_x_nm,
            "sigma_y_nm": sigma_y_nm,
            "photons": photon_counts,
            "lp_x_nm": localization_precision_nm(
                sigma_x_nm, photon_counts, **lp_kwargs
            ),
            "lp_y_nm": localization_precision_nm(
                sigma_y_nm, photon_counts, **lp_kwargs
            ),
        }
    )


class SmlmLocalizer(StreamingReconstructor):
    """Localize a blinking stack into a coordinate table."""

    #: Its results are localization tables, which the generic series stack
    #: (an image per timepoint along T) does not apply to.
    series_policy = "none"

    name = "SMLM localizer"
    id = "smlm-localizer"

    #: Localizes a whole movie into one table; a table per index could not be
    #: stacked, so it takes the whole input in one call.
    core_dims_in = WHOLE_INPUT
    output_kind = "localization"
    file_extensions = ["hdf5", "tiff", "tif", "zarr"]
    # Image stacks are what this localizes. Localization tables are not input
    # to it at all -- they open straight to a result, bypassing the
    # reconstructor -- but this is the tool a user is in when they want to
    # open one, so its Open dialog offers them.
    accepted_source_kinds = ("image", "localizations")
    description = "Single-molecule localization (net-gradient detect + fit)"
    default_save_subdir = "smlm"
    #: ``loop_selection`` picks one index per non-frame loop of a recorded
    #: multi-loop acquisition (see ``_select_frame_stream``); the GUI fills
    #: it from the source inspection, a workflow states it.
    extra_param_keys = ("loop_selection",)

    @classmethod
    def default_params(cls) -> dict:
        return {   'threshold': 500.0,
        'sigma': 1.0,
        'roi': 7,
        'method': 'gausslq',
        # None: the recording's own calibration answers (the widget's
        # 'From the recording'); a number overrides it.
        'pixel_size_nm': None,
        # Bin size of the histogram the result is first shown as.
        'preview_pixel_size_nm': DEFAULT_PREVIEW_PIXEL_SIZE_NM}

    @classmethod
    def param_spec(cls) -> tuple:
        return (
            ParamField(
                'threshold', 'float', 500.0, label='Net-gradient threshold',
                help='Minimum Picasso net gradient (inward slopes summed over the ROI) for a candidate peak. Tune with the Preview detection toggle: raise to reject noise, lower to catch dim emitters.',
                min=0, group='Detection',
            ),
            ParamField(
                'sigma', 'float', 1.0, label='Smoothing sigma',
                help='Gaussian pre-smoothing width in pixels', min=0, max=20, group='Detection',
            ),
            ParamField(
                'roi', 'int', 7, label='ROI size', help='Fitting window size in pixels (odd)',
                min=3, max=31, group='Detection',
            ),
            ParamField(
                'method', 'select', 'gausslq', label='Method',
                help='gausslq: centroid + moments; mle: Poisson Gaussian MLE',
                options=('gausslq', 'mle'), group='Fitting',
            ),
            ParamField(
                'pixel_size_nm', 'float', None, label='Pixel size',
                help="Empty: the recording's own calibration answers; a number overrides it",
                min=0.0, max=1000000.0, suffix='nm', group='Calibration', nullable=True,
            ),
            ParamField(
                'preview_pixel_size_nm', 'float', DEFAULT_PREVIEW_PIXEL_SIZE_NM,
                label='Preview pixel size',
                help='Bin size of the histogram the localizations are first shown as. '
                     'Finer bins show more and cost memory: the preview holds one float '
                     'per bin over the whole field.',
                min=1.0, max=1000000.0, suffix='nm', group='Rendering',
            ),
        )

    def __init__(self):
        self._logger = initLogger('SmlmLocalizer')

    def detection_preview(self, data_obj, displayed_image, params: dict):
        """Candidate spots of the displayed frame (detection only, no fitting)."""
        from .preview import compute_detection_preview

        threshold = float(params.get("threshold", 500.0))
        x, y = compute_detection_preview(
            displayed_image,
            threshold=threshold,
            roi=int(params.get("roi", 7)),
            sigma=float(params.get("sigma", 1.0)),
        )
        if len(x):
            status = f"Preview: {len(x)} candidate spot(s) on the displayed frame."
        else:
            status = (
                "Preview: 0 candidates \u2014 lower the net-gradient threshold "
                f"(now {threshold:g})."
            )
        return DetectionPreview(x, y, status)

    def make_param_widget(self, parent: QtWidgets.QWidget) -> QtWidgets.QWidget:
        return SmlmParamsWidget(parent)

    def make_metadata_dialog(self, parent: QtWidgets.QWidget) -> QtWidgets.QDialog | None:
        return None
    
    def make_session(self):
        """Create a fresh streaming session for live localization."""
        from .live_session import SmlmLiveSession
        return SmlmLiveSession()

    def process(
        self, data_obj: "DataObj", params: dict, context=None
    ) -> LocalizationResult:
        if context is not None:
            context.check_cancelled()
            context.report("inspect", 0, 1, "reading frames", fraction=0.0)
        data, source_shape = self._load_frames(data_obj)
        data, selection = self._select_frame_stream(data_obj, data, params)
        pixel_size_nm, calibration = self._pixel_size_nm(data_obj, params)
        locs = localize_stack(
            data,
            threshold=float(params.get("threshold", 500.0)),
            roi=int(params.get("roi", 7)),
            sigma=float(params.get("sigma", 1.0)),
            method=str(params.get("method", "gausslq")),
            pixel_size_nm=pixel_size_nm,
            on_frame=self._frame_reporter(context),
        )
        if context is not None:
            context.report(
                "finalize", 1, 1, f"{len(locs)} localizations", fraction=1.0
            )
        if len(locs) == 0:
            self._logger.warning(
                "0 localizations found. Tune the detection threshold with the "
                "Preview detection toggle in the SMLM parameters panel."
            )
        return LocalizationResult(
            name=f"{data_obj.name} localizations",
            locs=locs,
            pixel_size_nm=pixel_size_nm,
            dims="2D",
            source_name=data_obj.name,
            source_shape=source_shape,
            preview_pixel_size_nm=preview_pixel_size_nm(params),
            metadata={
                "threshold": float(params.get("threshold", 500.0)),
                "roi": int(params.get("roi", 7)),
                "fit_method": str(params.get("method", "gausslq")),
                **calibration,
                **({"loop_selection": selection} if selection else {}),
            },
        )

    @staticmethod
    def _frame_reporter(context) -> Callable[[int, int, int], None] | None:
        """Per-frame callback that reports progress and honours a cancel.

        Cancellation is checked on every frame; progress is published at most
        ``_PROGRESS_STEPS`` times, always including the last frame.
        """
        if context is None:
            return None
        last_step = -1

        def on_frame(done: int, total: int, localizations: int) -> None:
            nonlocal last_step
            context.check_cancelled()
            step = done * _PROGRESS_STEPS // max(1, total)
            if step == last_step and done != total:
                return
            last_step = step
            context.report(
                "assemble", done, total,
                f"frame {done}/{total}, {localizations} localizations",
                fraction=_LOAD_SHARE + (1.0 - _LOAD_SHARE) * done / max(1, total),
            )

        return on_frame

    def _select_frame_stream(
        self, data_obj: "DataObj", data: np.ndarray, params: dict
    ) -> tuple[np.ndarray, dict]:
        """Reduce a recorded multi-loop acquisition to one frame stream.

        SMLM treats every leading axis as chronological. When a recording says
        an axis is a condition, a channel or a scan coordinate, flattening it
        into the frame index mixes unrelated states into one blinking trace, so
        the caller has to say which one to localize.
        """
        resolved = getattr(data_obj, "acquisition_layout", None)
        # Refusing the user's data needs a statement, not an inference.
        if resolved is None or not resolved.is_authoritative:
            return data, {}
        layout = resolved.layout
        extra = non_frame_loops(layout)
        if not extra:
            return data, {}

        selection = dict(params.get("loop_selection") or {})
        unresolved = [loop for loop in extra if loop.id not in selection]
        if unresolved:
            names = ", ".join(f"{loop.id!r} ({loop.kind}, {loop.count})" for loop in extra)
            raise ValueError(
                f"This recording is not a plain frame stream: it also has "
                f"{names}. Localizing it as-is would flatten those into time "
                f"and mix unrelated states into one trace. Choose one index "
                f"per loop (loop_selection), or use a reconstructor that "
                f"understands them."
            )
        for loop in extra:
            index = int(selection[loop.id])
            if not 0 <= index < loop.count:
                raise ValueError(
                    f"Selection {index} for loop {loop.id!r} is outside "
                    f"0..{loop.count - 1}"
                )
        indices = frame_indices_for_selection(layout, selection)
        if not indices:
            raise ValueError(f"No frames match the selection {selection}")
        flat = np.asarray(data)
        flat = flat.reshape(-1, *flat.shape[-2:])
        # The range check above is against the layout, which describes the scan
        # that was *planned*. A recording stopped early holds fewer frames than
        # that, so a selection its own validator accepts can still point past
        # the end of the array -- and did, as a bare numpy IndexError naming an
        # axis, with nothing to say the position was never acquired.
        beyond = [index for index in indices if index >= len(flat)]
        if beyond:
            raise ValueError(
                f"The selection {selection} names scan position(s) this "
                f"recording does not contain: the layout plans "
                f"{len(indices)} frame(s) at indices up to {max(indices)}, "
                f"but only {len(flat)} were recorded. The acquisition was "
                f"stopped before reaching them."
            )
        return flat[indices], selection

    @staticmethod
    def _pixel_size_nm(data_obj: "DataObj", params: dict) -> tuple[float, dict]:
        """The pixel size a run uses; see :func:`resolve_pixel_size_nm`."""
        return resolve_pixel_size_nm(data_obj, params)

    @staticmethod
    def _load_frames(data_obj: "DataObj") -> tuple[np.ndarray, tuple[int, int] | None]:
        preloaded = data_obj.dataLoaded
        try:
            data_obj.checkAndLoadData()
            data = np.asarray(data_obj.data)
        finally:
            if not preloaded:
                data_obj.checkAndUnloadData()
        source_shape = tuple(data.shape[-2:]) if data.ndim >= 2 else None
        return data, source_shape


__all__ = [
    "DEFAULT_PREVIEW_PIXEL_SIZE_NM",
    "SmlmLocalizer",
    "iter_frames",
    "localize_stack",
    "preview_pixel_size_nm",
    "resolve_pixel_size_nm",
]
