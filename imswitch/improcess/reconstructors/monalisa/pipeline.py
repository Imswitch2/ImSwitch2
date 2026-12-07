"""The lattice reconstruction pipeline: calibrate, extract, place.

One entry point for every illumination lattice and every scan, built from the
parts next to it. :func:`reconstruct_scan` does everything for the frames of
one scan; it consists of

1. :func:`prepare_geometry`, once per recording: detect the lattice, refine
   it on the measured focus centres, calibrate the spot model, build the
   extraction operator, and check the scan against the lattice.
2. The orientation of the scan, read from the data
   (:func:`.scan_frame.choose_orientation`) unless it is given.
3. The shift factor of the foci, measured on the data
   (:func:`.reassignment.measure_shift_factor`): whether the recording is one
   of confined foci, whose amplitudes are placed, or of foci wide enough for
   every pixel of a spot to carry its own image.
4. :func:`reconstruct_stack`, once per stack: extract and place, or reassign.

This is the two-stage estimator of
``docs/monalisa_optimal_reconstruction.md``, as amended by the first
recordings (section 9). The scan is described by its step vectors and
integer positions in camera pixels: a raster of ``(num_fast, num_slow)``
steps whose orientation is read from the data, or the positions of every
frame as the acquisition layout records them (``scan_index``), which may
leave one camera axis unscanned -- that output axis is then spaced by the
projected focus columns of the illumination lattice.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from .calibration import PatternLocalization
from .cell_offsets import fit_cell_offsets
from .frame_gain import fit_frame_gain
from .extraction import (
    DEFAULT_MIN_PIXELS,
    DEFAULT_REACH_SIGMA,
    ExtractionOperator,
    ExtractionResult,
    calibrate_haze_sigma,
)
from .lattice import Lattice
from .pattern_detection import detect_pattern_with_settings
from .localization_settings import LocalizationSettings
from .dll_equivalent import DllFastExtractionOperator
from .placement import (
    COMMENSURATE_TOLERANCE,
    DEFAULT_SMOOTHING,
    Coverage,
    OutputRaster,
    PlacementPlan,
    PlacedImage,
    commensurability,
    coverage,
    lock_step_to_lattice,
    place,
    place_nearest,
    prepare_placement,
    sample_positions,
)
from .quality import seam_contrast
from .reassignment import (
    PinholeStack,
    ShiftFactor,
    measure_shift_factor,
    pinhole_stack,
    reassign,
)
from .scan_frame import (
    ORIENTATIONS,
    choose_orientation,
    orient_recorded_index,
    orient_step_columns,
    raster_scan_index,
)
from .local_extraction import LocalExtractionOperator
from .sharpen import wiener_sharpen
from .spot_model import SpotModel, _default_radius, calibrate_spot_model, shared_sigma_fit
from .footprint_suggestion import suggest_local_footprint_size
from .footprint_config import footprint_from_params

# A haze term is only used when it removes this share of the residual.
HAZE_RESIDUAL_RATIO = 0.8
# Below this shift factor a focus is confined: its amplitude is all it has.
CONFINED_SHIFT_FACTOR = 0.1


@dataclass(frozen=True)
class PipelineParams:
    """What remains to choose once the geometry is read from the data.

    Attributes:
        reach_sigma: Automatic Joint fit-pixel radius in spot sigmas.
        joint_footprint_mode: Joint pixel support selection: auto/fixed/lattice.
        joint_fit_radius_px: Fixed Joint circular fit radius in camera pixels.
        background: ``"none"``, ``"constant"``, ``"constant+haze"``, or
            ``"auto"``: constant, plus haze when the mean frame calls for it.
        haze_sigma_px: Haze width; fitted to the mean frame when ``None``.
        joint: Fit all foci of a frame together. ``False`` is the isolated
            per-focus fit, for comparison.
        spot_mode: How the focus centres and widths are taken from the
            calibration image, see :func:`.spot_model.calibrate_spot_model`.
            ``"shared"``, the lattice and one width, is the default: on
            recordings of cells the centres and widths of single foci depend
            on the specimen, and the field fitted to them did not improve a
            reconstruction. ``"field"`` is for a recording of a uniform
            specimen, which measures the distortion.
        spot_sigma_px: Spot width override; measured when ``None``.
        period_band_px: ``(shortest, longest)`` period the lattice detection
            considers.
        lock_tolerance: The scan step is locked to the lattice when that
            changes it by no more than this fraction; 0 keeps the step.
        commensurate_tolerance: Samples within this distance of a raster
            pixel, in raster pixels, are placed without interpolation.
        smoothing: Roughness penalty of the gridding.
        placement_mode: ``"auto"``, ``"direct"`` or ``"interpolate"``.
        device: Gaussian extraction backend, ``"CPU"`` or ``"GPU"``.
        reassignment: ``"auto"`` measures the shift factor and reassigns the
            pixels of the spots when the foci are not confined, ``"off"``
            places amplitudes, a number is the shift factor to reassign with.
        frame_gain: ``"smooth"`` divides every frame by its gain, fitted as
            a smooth function of the position in the scan
            (:mod:`.frame_gain`); ``"off"`` leaves the frames as they are.
        cell_offsets: ``"seams"`` takes the offset of every focus off its
            amplitudes, read from the borders of the cells
            (:mod:`.cell_offsets`); ``"off"`` does not.
        variance_weighting: Compute the extraction variance gain and use it
            when duplicate direct-placement samples are combined. Kept on by
            default for current lattice-result parity; Fast can disable it
            without paying the variance solves.
        sharpen_sigma_px: When given, the result also holds the image
            sharpened by a Wiener filter that undoes a Gaussian blur of this
            many output pixels (:mod:`.sharpen`).
        sharpen_regularization: Noise over signal power of that filter.
        pinhole_stack: ``"raw"`` adds the raw frames assembled into one
            image per pixel of the footprint, each where its focus was;
            ``"shifted"`` the same with every image moved by the shift
            factor times its offset; ``"off"`` neither
            (:func:`.reassignment.pinhole_stack`). A check that needs no
            model, at the price of memory: some 70 images of the size of
            the reconstruction.
    """

    reach_sigma: float = DEFAULT_REACH_SIGMA
    joint_footprint_mode: str = "auto"
    joint_fit_radius_px: float = 4.5
    background: str = "constant"
    haze_sigma_px: float | None = None
    joint: bool = True
    estimator: str = "joint"
    pixel_size_nm: float | None = None
    local_footprint_mode: str = "fixed"
    local_footprint_shape: str = "square"
    local_footprint_size: int = 9
    local_sampling: str = "camera_pixels"
    # None means a historical caller with estimator-specific footprint keys.
    footprint_shape: str | None = None
    footprint_mode: str | None = None
    footprint_size_px: float = 9.0
    footprint_sigma_factor: float = 2.5
    spot_mode: str = "shared"
    spot_sigma_px: float | None = None
    # ``fast`` detects the lattice directly from the mean frame (the variance
    # is only a fallback) and skips per-focus centre/width refinement when a
    # spot width is already supplied. ``full`` keeps the experimental
    # variance selection and robust focus refinement. Which detector reads
    # the lattice (general 2D or fast axis-aligned) is
    # ``localization_settings.detection``, independent of this choice.
    localization_refinement: str = "full"
    period_band_px: tuple[float, float] | None = None
    localization_settings: LocalizationSettings | None = None
    lock_tolerance: float = 0.02
    commensurate_tolerance: float = COMMENSURATE_TOLERANCE
    smoothing: float = DEFAULT_SMOOTHING
    placement_mode: str = "auto"
    device: str = "CPU"
    reassignment: str | float | tuple[float, float] = "auto"
    frame_gain: str = "smooth"
    cell_offsets: str = "seams"
    variance_weighting: bool = True
    sharpen_sigma_px: float | None = None
    sharpen_regularization: float = 0.1
    pinhole_stack: str = "off"


def needs_modulation_frame(params: PipelineParams) -> bool:
    """Whether Auto preparation needs the temporal-variance image."""
    return not (
        str(params.localization_refinement).lower() == "fast"
        and params.spot_sigma_px is not None
    )


@dataclass(frozen=True)
class StackGeometry:
    """Everything that is fixed for a recording."""

    localization: PatternLocalization
    lattice: Lattice
    spot_model: SpotModel
    operator: ExtractionOperator | LocalExtractionOperator | DllFastExtractionOperator
    raster: OutputRaster
    step: np.ndarray
    index_matrix: np.ndarray
    commensurate_residual: float
    coverage: Coverage
    params: PipelineParams
    shift_factor: ShiftFactor | None = None
    diagnostics: dict = field(default_factory=dict)


@dataclass(frozen=True)
class StackReconstruction:
    """The image planes of one stack.

    ``amplitude`` is the reconstruction; ``background`` and ``haze`` are the
    other coefficients of the fit, placed the same way.

    ``amplitude.variance`` is the variance of each pixel for white noise of
    the level the fit's residual shows. Photon noise is larger under the
    spots than between them, so for photon-limited frames the plane is a
    lower bound (it was 1.6 times too low on the synthetic scans of the
    tests); it is present for placed images only.

    ``owner`` says for every pixel which focus measured it (-1 where none
    did): the cells of the image, for :func:`.quality.seam_contrast`.

    ``sharpened`` is ``amplitude.image`` after the sharpening filter, when
    one was asked for; the estimate itself is never replaced by it.
    """

    amplitude: PlacedImage
    background: PlacedImage | None
    haze: PlacedImage | None
    noise_sigma: np.ndarray
    # Runtime-only fitted coefficients retained so Fast mode can re-place an
    # already extracted stack when only the scan orientation changes.  This
    # is deliberately not part of any persisted result format.
    extracted: ExtractionResult | None = field(default=None, repr=False, compare=False)
    owner: np.ndarray | None = None
    sharpened: np.ndarray | None = None
    pinholes: PinholeStack | None = None
    geometry: StackGeometry | None = None
    diagnostics: dict = field(default_factory=dict)


def axis_period(lattice: Lattice, axis: int) -> np.ndarray:
    """The lattice vector along camera axis ``axis`` (0 = x, 1 = y).

    Of the basis vectors, their sums and differences, the one closest in
    direction to the axis, pointing along it: ``a1`` for a lattice aligned
    with the axes, ``a1 - a2`` for a square lattice turned by 45 degrees. It
    is the pitch of the lattice cells along that axis, the pixel of the
    output raster along an axis the scan does not step.
    """
    a1 = np.asarray(lattice.a1, dtype=float)
    a2 = np.asarray(lattice.a2, dtype=float)
    unit = np.array([1.0, 0.0]) if int(axis) == 0 else np.array([0.0, 1.0])
    candidates = [a1, a2, a1 + a2, a1 - a2]
    candidates += [-v for v in candidates]
    return max(
        candidates,
        key=lambda v: float(v @ unit) / max(float(np.linalg.norm(v)), 1e-12),
    )


def projected_axis_period(lattice: Lattice, axis: int) -> float:
    """Spacing of regular focus columns projected onto a camera axis.

    A staggered/hexagonal lattice can have two alternating focus columns
    between successive lattice translations parallel to an axis.  In that
    case :func:`axis_period` returns the full translation (two columns), while
    an unscanned reconstruction axis needs one output pixel per projected
    focus column.

    Use the smallest significant basis projection when the other projection
    is an integer multiple of it (within 5 %).  This covers rectangular and
    staggered/hexagonal grids.  For a generally rotated lattice whose
    projections do not form a regular 1-D grid, fall back to the full lattice
    translation used historically.
    """
    axis = int(axis)
    # A reduced basis has the shortest vectors, whose projections are the
    # column spacings; a long basis vector's projection need not be.
    reduced = lattice.reduced()
    basis = np.asarray([reduced.a1, reduced.a2], dtype=float)
    components = np.abs(basis[:, axis])
    scale = float(np.max(components))
    if scale <= 1e-12:
        return abs(float(axis_period(lattice, axis)[axis]))

    # Ignore tiny leakage from an almost axis-aligned localization.
    significant = components[components > 0.05 * scale]
    if significant.size == 1:
        return float(significant[0])

    for candidate in sorted(float(value) for value in significant):
        multiples = np.rint(significant / candidate)
        if np.any(multiples < 1):
            continue
        residual = np.max(np.abs(significant / candidate - multiples))
        if residual <= 0.05:
            # Refine the pitch from all projections instead of privileging
            # either noisy measured basis vector.
            pitch = float(np.dot(multiples, significant) / np.dot(multiples, multiples))
            return pitch

    return abs(float(axis_period(lattice, axis)[axis]))


def complete_step(
    step: np.ndarray | None,
    lattice: Lattice,
    scan_index: np.ndarray,
    aspect: float | None = None,
) -> tuple[np.ndarray, tuple[int, ...]]:
    """The step matrix with what the lattice has to supply filled in.

    ``step`` is 2x2 with the camera-space vectors of one scan step along the
    camera's x and y as columns. A column of NaN is an axis whose step the
    recording does not say -- the whole matrix ``None`` is both -- and is
    taken from the lattice. For an axis the scan does not step, the output
    spacing is the projected focus-column period (which is half a full
    translation for a staggered grid). For a scanned axis whose pixel size is
    unknown, the lattice period is divided by the number of scan positions so
    the scan covers the cell once.

    When the scan steps both axes and says neither step in camera pixels,
    the step is the one that covers the cell once -- the scan of a cell that
    is not aligned with the camera is not along its lattice vectors -- with
    the two steps in the ratio ``aspect`` (x over y) when the recording
    says it, equal otherwise. A 22 x 11 scan of 35 and 70 nm steps is not
    a scan of equal steps.

    Returns the step and the axes (0 = x, 1 = y) that were completed.
    """
    scan_index = np.rint(np.asarray(scan_index)).astype(int).reshape(-1, 2)
    counts = tuple(int(np.unique(scan_index[:, axis]).size) for axis in (0, 1))
    if step is None:
        filled = np.full((2, 2), np.nan)
    else:
        filled = np.array(step, dtype=float).reshape(2, 2)
    missing = tuple(axis for axis in (0, 1) if not np.all(np.isfinite(filled[:, axis])))
    if not missing:
        return filled, ()
    if len(missing) == 2 and min(counts) > 1:
        positions = np.unique(scan_index, axis=0).shape[0]
        area = lattice.cell_area / positions           # pitch_x * pitch_y
        ratio = float(aspect) if aspect and np.isfinite(aspect) and aspect > 0 else 1.0
        pitch_y = float(np.sqrt(area / ratio))
        return np.diag([ratio * pitch_y, pitch_y]), (0, 1)
    for axis in missing:
        if counts[axis] == 1:
            # An unscanned axis is an output coordinate, not a stage motion.
            # Keep it camera-axis aligned and use one pixel per projected
            # focus column.  For a staggered lattice this can be half the
            # full lattice translation returned by axis_period().
            filled[:, axis] = 0.0
            filled[axis, axis] = projected_axis_period(lattice, axis)
        else:
            filled[:, axis] = axis_period(lattice, axis) / counts[axis]
    return filled, missing


def prepare_geometry(
    mean_frame: np.ndarray,
    step: np.ndarray | None,
    scan_index: np.ndarray,
    params: PipelineParams | None = None,
    lattice: Lattice | None = None,
    localization: PatternLocalization | None = None,
    modulation_frame: np.ndarray | None = None,
    pixel_mask: np.ndarray | None = None,
    step_aspect: float | None = None,
) -> StackGeometry:
    """Read the geometry of a recording from its frames and its scan.

    Args:
        mean_frame: Mean of the frames of one scan.
        step: 2x2, the camera-space vectors of one scan step along the
            camera's x and y, as columns. A column of NaN, or ``None`` for
            both, is taken from the lattice (:func:`complete_step`): the
            period along that axis over the number of positions the scan
            has along it -- for an axis that is not scanned, the spacing
            of the lattice's focus columns along it
            (:func:`projected_axis_period`).
        scan_index: ``(frames, 2)`` integer scan positions in steps.
        params: Pipeline parameters.
        lattice: The illumination lattice, when already known; detected
            otherwise.
        modulation_frame: Temporal variance of the frames. When given, the
            lattice and the spots are measured on it instead of on the mean
            frame: it shows the foci without the static background.
        pixel_mask: ``(rows, cols)`` bool, ``False`` for camera pixels the
            extraction is to leave out.
        step_aspect: The x step over the y step when the recording says
            both but not the pixel size (:func:`complete_step`).
    """
    params = params or PipelineParams()
    if params.localization_settings is not None and params.period_band_px is None:
        settings = params.localization_settings
        params = replace(params, period_band_px=settings.period_band_px())
    mean_frame = np.asarray(mean_frame, dtype=float)
    rows, cols = mean_frame.shape
    if localization is None:
        supplied_lattice = lattice is not None
        finding = find_localization(mean_frame, modulation_frame, params, lattice=lattice)
        calibration, lattice, first = finding.calibration, finding.lattice, finding.spot
        localization = PatternLocalization.from_lattice(
            lattice,
            source=(
                "supplied-lattice" if supplied_lattice
                else "auto-fast" if calibration.name.endswith("-fast")
                else "auto"
            ),
        )
        image = calibration.image
        modulation = calibration.name.startswith("variance")
        lattice_residual = finding.lattice_residual_px
    else:
        lattice = localization.lattice
        inner_x, inner_y = localization.points_in_frame(rows, cols)
        if inner_x.size == 0:
            raise ValueError("The supplied localization has no foci inside the frame")
        if params.spot_sigma_px is not None:
            # Manual localization + manual/default FWHM is the true Fast
            # calibration path: use exactly what the user supplied.  Do not
            # run the automatic shared-width/centre calibration merely to
            # overwrite it afterwards.
            image = mean_frame
            modulation = False
            first = SpotModel.uniform(inner_x, inner_y, float(params.spot_sigma_px))
        else:
            calibration = choose_calibration_image(
                mean_frame, modulation_frame, params, lattice=lattice
            )
            image = calibration.image
            modulation = calibration.name == "variance"
            first = calibrate_spot_model(
                image, inner_x, inner_y, None,
                mode="measured", modulation=modulation,
            )
        lattice_residual = np.nan

    final_sigma = (
        float(params.spot_sigma_px)
        if params.spot_sigma_px is not None
        else float(first.shared_sigma)
    )
    margin = 3.0 * final_sigma
    fit = footprint_from_params(vars(params), estimator=params.estimator)
    if fit.shape == "lattice" or params.estimator == "dll_python":
        if len(localization.motif) != 1:
            raise ValueError(
                "Unit cells require a single-motif axis-aligned rectangular lattice"
            )
        # Preserve neighboring canonical cells at camera boundaries so their
        # ownership is not accidentally expanded into the nearest valid cell.
        margin = max(margin, 0.6 * max(np.linalg.norm(lattice.matrix, axis=0)))
    x, y = localization.points_in_frame(rows, cols, margin=margin)
    if params.spot_sigma_px is not None:
        spot_model = SpotModel.uniform(x, y, final_sigma)
        spot_model.diagnostics.update({"mode": "manual", "image": "configured"})
    else:
        spot_model = calibrate_spot_model(
            image, x, y, first.shared_sigma, mode=params.spot_mode, modulation=modulation
        )
    sigma = spot_model.sigma
    if params.spot_sigma_px is not None:
        sigma = np.full(x.shape, float(params.spot_sigma_px))

    background = params.background
    haze_sigma = params.haze_sigma_px
    haze_ratio = None
    if background in ("auto", "constant+haze") and haze_sigma is None:
        haze_sigma, haze_ratio = calibrate_haze_sigma(
            mean_frame, spot_model.x, spot_model.y, sigma,
            reach_sigma=params.reach_sigma,
        )
    if background == "auto":
        use_haze = haze_ratio is not None and haze_ratio <= HAZE_RESIDUAL_RATIO
        background = "constant+haze" if use_haze else "constant"

    estimator = str(params.estimator).lower()
    # A single geometric support policy is resolved independently of the
    # estimator. Changing Local <-> Joint must not silently change fit pixels.
    shared_sigma = float(np.median(np.asarray(sigma)))
    resolved_size = fit.resolved_size(localization, shared_sigma)
    if estimator == "local":
        if background not in ("none", "constant"):
            raise ValueError("Local Gaussian extraction supports constant or no background")
        if pixel_mask is not None:
            raise ValueError("Local Gaussian extraction does not support pixel masks")
        if params.variance_weighting:
            raise ValueError("Variance weighting requires Joint Gaussian extraction")
        # ISM uses the original sensor pixels. Local bilinear interpolation
        # changes those observations, so only native camera sampling can feed
        # the shared reassignment stage. Raw pinhole stacks are independent of
        # the Gaussian estimator and need no such restriction.
        if params.reassignment != "off" and params.local_sampling != "camera_pixels":
            raise ValueError(
                "Local reassignment requires original camera-pixel sampling"
            )
        # Unit-cell support uses actual camera pixels; Local's existing DLL
        # geometry path already implements this without changing its solver.
        if fit.shape == "lattice" and params.local_sampling != "camera_pixels":
            raise ValueError("Lattice unit cells require original camera-pixel sampling")
        sampling = params.local_sampling
        operator = LocalExtractionOperator.build(
            spot_model.x, spot_model.y, sigma, (rows, cols),
            background=background,
            footprint_shape={"square": "rectangular", "circle": "circular",
                             "lattice": "lattice"}[fit.shape],
            footprint_size=int(resolved_size) if fit.shape == "square" else 3,
            pinhole_radius_px=(resolved_size / 2.0 if resolved_size is not None else 1.0),
            sampling=sampling, lattice=lattice if fit.shape == "lattice" else None,
            focus_coordinates="localized",
        )
    elif estimator == "dll_python":
        if background != "constant":
            raise ValueError("DLL-equivalent requires the 9999-nm constant background basis")
        if pixel_mask is not None:
            raise ValueError("DLL-equivalent does not support camera pixel masks")
        if params.variance_weighting or params.reassignment != "off" or params.pinhole_stack != "off":
            raise ValueError("DLL-equivalent does not support variance weighting, ISM or pinhole stacks")
        operator = DllFastExtractionOperator.build(
            spot_model.x, spot_model.y, sigma, (rows, cols),
            lattice=lattice, background=background, pixel_size_nm=params.pixel_size_nm,
        )
    elif estimator == "joint":
        if fit.shape == "lattice":
            support_mode, radius = "lattice", None
        elif fit.shape == "square":
            support_mode, radius = "fixed", None
        elif fit.mode == "fwhm":
            # Preserve exact per-focus sigma scaling of historical Joint Auto.
            support_mode, radius = "auto", None
        else:
            support_mode, radius = "fixed", resolved_size / 2.0
        operator = ExtractionOperator.build(
            spot_model.x, spot_model.y, sigma, (rows, cols),
            reach_sigma=fit.sigma_factor,
            footprint_mode=support_mode,
            fit_shape="square" if fit.shape == "square" else "circle",
            fit_size_px=resolved_size if fit.shape == "square" else None,
            fit_radius_px=radius,
            lattice=lattice if fit.shape == "lattice" else None,
            background=background,
            haze_sigma=haze_sigma if background == "constant+haze" else None,
            joint=params.joint,
            pixel_mask=pixel_mask,
            min_pixels=DEFAULT_MIN_PIXELS if pixel_mask is None else DEFAULT_MIN_PIXELS // 2,
        )
    else:
        raise ValueError(f"Unknown Gaussian estimator {params.estimator!r}")

    scan_index = np.rint(np.asarray(scan_index)).astype(int).reshape(-1, 2)
    step, completed = complete_step(step, lattice, scan_index, step_aspect)
    # "Given" means the scan's own step is known: an unscanned axis takes
    # its pixel from the lattice without making the step a guess.
    scanned = tuple(
        axis for axis in (0, 1) if np.unique(scan_index[:, axis]).size > 1
    )
    step_given = not any(axis in completed for axis in scanned)
    nominal_step = step
    lock_change = 0.0
    if params.lock_tolerance > 0:
        step, lock_change = lock_step_to_lattice(
            lattice.matrix, step, params.lock_tolerance, scan_index=scan_index
        )
    index_matrix, residual = commensurability(lattice.matrix, step)
    cell_coverage = coverage(index_matrix, scan_index)
    raster = OutputRaster.covering((rows, cols), step, lattice.offset)

    calibration_info = locals().get("calibration")
    diagnostics = {
        "lattice": lattice.describe(),
        "lattice_fit_residual_px": lattice_residual,
        "calibration_image": (
            calibration_info.name if calibration_info is not None else "configured"
        ),
        "calibration_contrast": (
            dict(calibration_info.contrast) if calibration_info is not None else {}
        ),
        "calibration_width_ratio": (
            calibration_info.width_ratio if calibration_info is not None else None
        ),
        "step_aspect": step_aspect,
        "spot_sigma_px": spot_model.shared_sigma,
        "spot_model": dict(spot_model.diagnostics),
        "background": background,
        "haze_sigma_px": haze_sigma if background == "constant+haze" else None,
        "haze_residual_ratio": haze_ratio,
        "num_foci": int(operator.valid.sum()),
        "estimator": estimator,
        "dll_equivalent_model": (
            "independent DLL unit cells; peak amplitude (DLL integrated "
            "reference normalized by 2πσ²); 9999 nm background; CPU extraction"
            if estimator == "dll_python" else None
        ),
        "footprint_shape": fit.shape,
        "footprint_mode": fit.mode,
        "footprint_size_px": fit.size_px,
        "footprint_sigma_factor": fit.sigma_factor,
        "resolved_footprint_size_px": resolved_size,
        # Historical aliases remain for old diagnostic consumers, but report
        # the *effective* common support rather than stale old UI defaults.
        "joint_footprint_mode": (
            "lattice" if fit.shape == "lattice" else
            "auto" if fit.shape == "circle" and fit.mode == "fwhm" else "fixed"
        ) if estimator == "joint" else None,
        "joint_fit_radius_px": (
            resolved_size / 2.0 if estimator == "joint" and fit.shape == "circle"
            and fit.mode != "fwhm" else None
        ),
        "joint_fit_pixel_count": operator.num_fit_pixels if estimator == "joint" else None,
        "local_footprint_mode": fit.mode if estimator == "local" else None,
        "local_footprint_shape": fit.shape if estimator == "local" else None,
        "local_footprint_size": resolved_size if estimator == "local" else None,
        "local_sampling": params.local_sampling if estimator == "local" else None,
        "nominal_step_px": nominal_step.tolist(),
        "step_given": step_given,
        "step_completed_axes": tuple("xy"[axis] for axis in completed),
        "scanned_axes": tuple("xy"[axis] for axis in scanned),
        "step_px": step.tolist(),
        "step_lock_change": lock_change,
        "step_locked": bool(not np.array_equal(step, nominal_step)),
        "commensurate_residual": residual,
        "coverage_cell_pixels": cell_coverage.cell_pixels,
        "coverage_holes": cell_coverage.holes,
        "coverage_overlaps": cell_coverage.overlaps,
    }
    return StackGeometry(
        localization=localization,
        lattice=lattice,
        spot_model=spot_model,
        operator=operator,
        raster=raster,
        step=step,
        index_matrix=index_matrix,
        commensurate_residual=residual,
        coverage=cell_coverage,
        params=params,
        diagnostics=diagnostics,
    )


def geometry_with_step(
    geometry: StackGeometry,
    step: np.ndarray | None,
    scan_index: np.ndarray,
    aspect: float | None = None,
) -> StackGeometry:
    """The geometry of the same recording for another step and scan.

    The lattice, the spot model and the extraction operator depend on the
    frames alone and are kept; the step (completed from the lattice where it
    is NaN, locked to it), the raster and the coverage are read anew. This
    is how the orientation of a recorded scan is tried: every orientation
    puts the scan on a raster of its own.
    """
    params = geometry.params
    lattice = geometry.lattice
    rows, cols = geometry.operator.frame_shape
    scan_index = np.rint(np.asarray(scan_index)).astype(int).reshape(-1, 2)
    step, completed = complete_step(step, lattice, scan_index, aspect)
    scanned = tuple(
        axis for axis in (0, 1) if np.unique(scan_index[:, axis]).size > 1
    )
    nominal_step = step
    lock_change = 0.0
    if params.lock_tolerance > 0:
        step, lock_change = lock_step_to_lattice(
            lattice.matrix, step, params.lock_tolerance, scan_index=scan_index
        )
    index_matrix, residual = commensurability(lattice.matrix, step)
    cell_coverage = coverage(index_matrix, scan_index)
    raster = OutputRaster.covering((rows, cols), step, lattice.offset)
    diagnostics = dict(geometry.diagnostics)
    diagnostics.update(
        step_aspect=aspect,
        nominal_step_px=nominal_step.tolist(),
        step_given=not any(axis in completed for axis in scanned),
        step_completed_axes=tuple("xy"[axis] for axis in completed),
        scanned_axes=tuple("xy"[axis] for axis in scanned),
        step_px=step.tolist(),
        step_lock_change=lock_change,
        step_locked=bool(not np.array_equal(step, nominal_step)),
        commensurate_residual=residual,
        coverage_cell_pixels=cell_coverage.cell_pixels,
        coverage_holes=cell_coverage.holes,
        coverage_overlaps=cell_coverage.overlaps,
    )
    return replace(
        geometry,
        raster=raster,
        step=step,
        index_matrix=index_matrix,
        commensurate_residual=residual,
        coverage=cell_coverage,
        diagnostics=diagnostics,
    )


#: The variance frame is calibrated on unless the foci explain less than
#: this fraction of what they explain on the mean frame. On two dim
#: recordings the variance was shot noise (the foci explained 0.04 and 0.08
#: of it, against 0.25 and 0.42 of the mean frame); on six others the
#: variance kept 0.76 to 2.8 times the mean frame's contrast.
VARIANCE_CONTRAST_RATIO = 0.5

#: Spots the scan modulates have, in the temporal variance, the square of
#: their shape: a Gaussian narrower by sqrt(2). Shot noise is proportional
#: to the mean and as wide as it. A variance frame whose spots are not
#: narrower than the mean frame's by more than the midpoint between the
#: two is noise, and widening it by sqrt(2) would read the spots 1.4 times
#: too wide -- with the extraction, the shift factor and the resolution
#: estimate after them.
SHOT_NOISE_WIDTH_RATIO = 0.5 * (1.0 + 1.0 / np.sqrt(2.0))


@dataclass(frozen=True)
class CalibrationImage:
    """The image the lattice and the spots are measured on, and why.

    ``contrast`` maps each candidate (``"variance"``, ``"mean"``) to the
    fraction of it the foci explain (:class:`.spot_model.SharedSigmaFit`),
    NaN where the lattice could not be found on it. ``sigma`` is the shared
    spot width of the chosen image, before the widening of a variance.
    """

    name: str
    image: np.ndarray
    lattice: Lattice
    sigma: float
    contrast: dict[str, float]
    width_ratio: float | None = None
    """Spot width on the variance frame over that on the mean frame, before
    the widening; near ``1/sqrt(2)`` for modulation, near 1 for shot noise."""
    detection: str = ""
    """How the lattice was detected (:meth:`.pattern_detection.PatternDetection.describe`);
    empty when it was supplied."""


def choose_calibration_image(
    mean_frame: np.ndarray,
    modulation_frame: np.ndarray | None,
    params: PipelineParams | None = None,
    lattice: Lattice | None = None,
) -> CalibrationImage:
    """Pick the variance frame, or the mean frame when the variance is noise.

    The temporal variance shows the foci without the static background,
    and is preferred; but on a dim recording it is the shot noise of the
    mean, flat, and the lattice read from it and the widths fitted on it
    are not the foci's. Each candidate is scored by the fraction of it the
    foci explain, and the variance is kept unless it falls below
    :data:`VARIANCE_CONTRAST_RATIO` of the mean frame's.
    """
    params = params or PipelineParams()
    settings = params.localization_settings or LocalizationSettings()
    band = params.period_band_px or settings.period_band_px()
    mean_frame = np.asarray(mean_frame, dtype=float)
    candidates = []
    if modulation_frame is not None:
        candidates.append(("variance", np.asarray(modulation_frame, dtype=float)))
    candidates.append(("mean", mean_frame))

    scored = {}
    detections = {}
    failure = None
    for name, image in candidates:
        try:
            if lattice is not None:
                found = lattice
            else:
                detection = detect_pattern_with_settings(image, settings, band)
                found = detection.lattice
                detections[name] = detection.describe()
            x, y = found.points_in_frame(*image.shape)
            fit = shared_sigma_fit(image, x, y, radius=_default_radius(x, y, 2.0))
        except ValueError as exc:
            failure = failure or exc
            scored[name] = None
            continue
        scored[name] = (image, found, fit)
    contrast = {
        name: (np.nan if scored[name] is None else scored[name][2].explained)
        for name, _ in candidates
    }
    if all(value is None for value in scored.values()):
        raise failure
    chosen = "mean"
    width_ratio = None
    if scored.get("variance") is not None and (
        scored["mean"] is None
        or contrast["variance"] >= VARIANCE_CONTRAST_RATIO * contrast["mean"]
    ):
        chosen = "variance"
        if scored["mean"] is not None and scored["mean"][2].sigma > 0:
            width_ratio = float(scored["variance"][2].sigma / scored["mean"][2].sigma)
            if width_ratio > SHOT_NOISE_WIDTH_RATIO:
                # As wide as the mean: the variance is the shot noise of the
                # mean, not the modulation, and says nothing the mean does not.
                chosen = "mean"
    image, found, fit = scored[chosen]
    return CalibrationImage(chosen, image, found, fit.sigma, contrast, width_ratio,
                            detection=detections.get(chosen, ""))


@dataclass(frozen=True)
class FociFinding:
    """Where the foci are, read from the frames and nothing else.

    The first half of :func:`prepare_geometry`, and what the reconstructor's
    preview draws on the raw frames: the lattice, refined on the measured
    centres of the foci inside the frame, and the spot width.
    """

    calibration: CalibrationImage
    lattice: Lattice
    spot: SpotModel
    lattice_residual_px: float

    def points(self, num_rows: int, num_cols: int) -> tuple[np.ndarray, np.ndarray]:
        """The foci inside a frame of that size, ``(x, y)`` in camera pixels."""
        return self.lattice.points_in_frame(num_rows, num_cols)

    def describe(self) -> str:
        """One line for a status label or a log."""
        a1 = np.linalg.norm(self.lattice.a1)
        a2 = np.linalg.norm(self.lattice.a2)
        rows, cols = self.calibration.image.shape
        count = self.points(rows, cols)[0].size
        detection = (
            f" by {self.calibration.detection}" if self.calibration.detection else ""
        )
        if self.calibration.name.endswith("-fast"):
            return (
                f"{count} foci on a lattice of {a1:.2f} x {a2:.2f} px; "
                f"configured spot sigma {self.spot.shared_sigma:.2f} px; "
                f"read from the {self.calibration.name.removesuffix('-fast')} frame"
                f"{detection}"
            )
        measured = self.spot.diagnostics.get("num_measured", 0)
        contrast = ", ".join(
            f"{name} {value:.2f}" for name, value in self.calibration.contrast.items()
            if np.isfinite(value)
        )
        return (
            f"{count} foci on a lattice of {a1:.2f} x {a2:.2f} px, "
            f"{measured} of them measured; spot sigma {self.spot.shared_sigma:.2f} px; "
            f"read from the {self.calibration.name} frame{detection} "
            f"(foci contrast: {contrast})"
        )


def find_foci(
    mean_frame: np.ndarray,
    modulation_frame: np.ndarray | None = None,
    params: PipelineParams | None = None,
    lattice: Lattice | None = None,
) -> FociFinding:
    """Find the lattice of foci and their width on the frames.

    The image is chosen by :func:`choose_calibration_image`; the lattice is
    refined on the centres of the foci measured on it. A lattice finer than
    three spot widths is a harmonic of the pattern and refused.
    """
    params = params or PipelineParams()
    mean_frame = np.asarray(mean_frame, dtype=float)
    rows, cols = mean_frame.shape
    calibration = choose_calibration_image(
        mean_frame, modulation_frame, params, lattice=lattice
    )
    image, lattice = calibration.image, calibration.lattice
    modulation = calibration.name == "variance"

    # Refine the lattice on the measured centres of the foci inside the frame.
    inner_x, inner_y = lattice.points_in_frame(rows, cols)
    first = calibrate_spot_model(
        image, inner_x, inner_y, params.spot_sigma_px,
        mode="measured", modulation=modulation,
    )
    measured = first.measured if first.measured is not None else np.zeros(0, bool)
    lattice_residual = np.nan
    if measured.sum() >= 6:
        lattice, residual = lattice.fit_to_points(
            first.x[measured], first.y[measured]
        )
        lattice_residual = float(np.sqrt(np.mean(np.sum(residual**2, axis=1))))

    # Foci closer than three of their widths are not foci of their own: a
    # lattice that fine is a harmonic of the one that is there.
    spacing = lattice.nearest_spacing()
    if spacing < 3.0 * first.shared_sigma:
        raise ValueError(
            f"The lattice found has a period of {spacing:.2f} px, finer than "
            f"spots of sigma {first.shared_sigma:.2f} px allow: it is a "
            "harmonic of the pattern. Give the band of periods to look in "
            "(period_band_px), or a larger frame"
        )
    return FociFinding(calibration, lattice, first, lattice_residual)


def find_localization(
    mean_frame: np.ndarray,
    modulation_frame: np.ndarray | None = None,
    params: PipelineParams | None = None,
    lattice: Lattice | None = None,
) -> FociFinding:
    """Resolve Auto localization at the refinement level selected by ``params``.

    ``fast`` is intentionally close to the historical Fast-Gauss contract:
    detect the lattice, use the configured spot width, and stop.  It avoids
    per-focus centre/width fitting.  The mean frame is tried first; variance
    is only a fallback when the lattice cannot be detected there. The
    detector is ``localization_settings.detection``: the general 2D one, or
    the much faster axis-aligned one for live and quick processing
    (:func:`.pattern_detection.detect_pattern`).

    ``full`` delegates to :func:`find_foci`, retaining the experimental
    variance selection, per-focus measurement and lattice refinement.
    """
    params = params or PipelineParams()
    fast = (
        str(params.localization_refinement).lower() == "fast"
        and params.spot_sigma_px is not None
    )
    if not fast:
        return find_foci(mean_frame, modulation_frame, params, lattice=lattice)

    mean_frame = np.asarray(mean_frame, dtype=float)
    rows, cols = mean_frame.shape
    settings = params.localization_settings or LocalizationSettings()
    band = params.period_band_px or settings.period_band_px()
    chosen_name = "mean-fast"
    chosen_image = mean_frame
    found = lattice
    detection_note = ""
    first_failure = None
    if found is None:
        try:
            detection = detect_pattern_with_settings(chosen_image, settings, band)
        except ValueError as exc:
            first_failure = exc
            if modulation_frame is None:
                raise
            chosen_name = "variance-fast"
            chosen_image = np.asarray(modulation_frame, dtype=float)
            try:
                detection = detect_pattern_with_settings(chosen_image, settings, band)
            except ValueError:
                raise first_failure
        found = detection.lattice
        detection_note = detection.describe()

    x, y = found.points_in_frame(rows, cols)
    if x.size == 0:
        raise ValueError("The detected localization has no foci inside the frame")
    sigma = float(params.spot_sigma_px)
    spacing = found.nearest_spacing()
    if spacing < 3.0 * sigma:
        raise ValueError(
            f"The lattice found has a period of {spacing:.2f} px, finer than "
            f"configured spots of sigma {sigma:.2f} px allow: it is likely a "
            "harmonic. Set an expected period/tolerance in Localization settings."
        )
    spot = SpotModel.uniform(x, y, sigma)
    spot.diagnostics.update({"mode": "configured", "image": chosen_name})
    calibration = CalibrationImage(
        chosen_name, chosen_image, found, sigma, contrast={}, width_ratio=None,
        detection=detection_note,
    )
    return FociFinding(calibration, found, spot, np.nan)


def _oriented_aspect(aspect: float | None, orientation: str) -> float | None:
    """The x-over-y step ratio in camera axes for a stage-to-camera mapping."""
    if aspect is None or not np.isfinite(aspect) or aspect <= 0:
        return None
    return float(aspect) if orientation[1] == "x" else 1.0 / float(aspect)


def _raster_coordinates(geometry: StackGeometry, scan_index: np.ndarray):
    offsets = np.asarray(scan_index, dtype=float) @ geometry.step.T
    model = geometry.spot_model
    qx, qy = sample_positions(model.x, model.y, offsets[:, 0], offsets[:, 1])
    return geometry.raster.coordinates(qx, qy)


def _scanned_camera_axes(geometry: StackGeometry, scan_index: np.ndarray) -> np.ndarray:
    """Boolean camera X/Y mask for directions genuinely sampled by the scan."""
    offsets = (
        np.asarray(scan_index, dtype=float).reshape(-1, 2)
        @ np.asarray(geometry.step, dtype=float).T
    )
    if offsets.size == 0:
        return np.zeros(2, dtype=bool)
    span = np.nanmax(offsets, axis=0) - np.nanmin(offsets, axis=0)
    return np.isfinite(span) & (np.abs(span) > 1e-12)


def _masked_reassignment(values, geometry: StackGeometry, scan_index: np.ndarray):
    """Mask one or two camera-axis reassignment values to sampled directions."""
    scanned = _scanned_camera_axes(geometry, scan_index)
    if not np.any(scanned):
        return None
    values = np.asarray(values, dtype=float).reshape(-1)
    if values.size == 1:
        values = np.repeat(values, 2)
    elif values.size != 2:
        raise ValueError("Reassignment factor must be one value or (x, y)")
    values = np.where(scanned, values, 0.0)
    return tuple(float(v) for v in values)


def _shift_factor_to_use(geometry: StackGeometry, scan_index: np.ndarray):
    """The camera-axis shift factor to reassign with.

    Reassignment is meaningful only along camera-plane directions actually
    sampled by the scan.  This matters for e.g. YZ data: an X displacement
    must not be introduced merely because the detector image has an X axis.
    Scalar manual factors are broadcast only onto scanned camera axes;
    asymmetric factors are masked the same way.
    """
    choice = geometry.params.reassignment
    if isinstance(choice, str):
        if choice == "off":
            return None
        if choice != "auto":
            raise ValueError(f"Unknown reassignment {choice!r}")
        factor = geometry.shift_factor
        if factor is None:
            return None
        values = _masked_reassignment(
            (factor.alpha_x, factor.alpha_y), geometry, scan_index
        )
        if values is None:
            return None
        scanned_values = [abs(value) for value in values if abs(value) > 0.0]
        if not scanned_values or max(scanned_values) < CONFINED_SHIFT_FACTOR:
            return None
        return values
    return _masked_reassignment(choice, geometry, scan_index)


def resolve_scan_frame_gain(
    extracted: ExtractionResult,
    valid: np.ndarray,
    scan_shape: tuple[int, int],
    positions: tuple[np.ndarray, np.ndarray] | None,
    mode: str,
) -> tuple[np.ndarray | None, dict]:
    """Resolve per-frame intensity correction from *already fitted* amplitudes.

    Finite scans and completed streaming timepoints use exactly the same
    model, scan traversal coordinates, and low-signal fallback.  This
    belongs to the scientific pipeline rather than the streaming executor:
    provisional images can remain uncorrected until a complete scan exists.
    """
    if mode == "off":
        return None, {}
    if mode != "smooth":
        raise ValueError(f"Unknown frame gain {mode!r}")
    try:
        fitted = fit_frame_gain(
            extracted.amplitude[:, valid], scan_shape, positions=positions,
        )
    except ValueError as error:
        # No usable signal: retain the uncorrected image rather than failing
        # this independent timepoint or the whole acquisition.
        return None, {"frame_gain_skipped": str(error)}
    gain = fitted.gain
    return gain, {
        "frame_gain_rms": fitted.rms,
        "frame_gain_residual_rms": fitted.residual_rms,
        "frame_gain_range": (float(gain.min()), float(gain.max())),
    }

def prepare_stack_placement(
    geometry: StackGeometry, scan_index: np.ndarray
) -> tuple[PlacementPlan, np.ndarray]:
    """Prepare the invariant placement mapping of one in-plane scan.

    Timepoints/Z planes of one recording normally traverse the same scan
    positions.  The unified merger initially rebuilt this mapping for every
    stack; mature Fast Gauss prepared the equivalent scatter map once.  Keep
    the generic placement implementation, but make its reusable part explicit.
    """
    scan_index = np.asarray(scan_index, dtype=float).reshape(-1, 2)
    gx, gy = _raster_coordinates(geometry, scan_index)
    valid = geometry.operator.valid
    gx, gy = gx[:, valid], gy[:, valid]
    plan = prepare_placement(
        gx, gy, geometry.raster.shape,
        tolerance=geometry.params.commensurate_tolerance,
        smoothing=geometry.params.smoothing,
        mode=geometry.params.placement_mode,
    )
    focus = np.broadcast_to(np.flatnonzero(valid)[None, :], gx.shape)
    owner = place_nearest(gx, gy, focus, geometry.raster.shape).image
    owner = np.where(np.isfinite(owner), owner, -1).astype(np.int64)
    return plan, owner


def reconstruct_stack(
    frames: np.ndarray | None,
    geometry: StackGeometry,
    scan_index: np.ndarray,
    frame_gain: np.ndarray | None = None,
    extracted: ExtractionResult | None = None,
    prepared_placement: tuple[PlacementPlan, np.ndarray] | None = None,
) -> StackReconstruction:
    """Reconstruct one stack: the frames of one scan of the cell.

    Args:
        frames: ``(frames, rows, cols)``.
        geometry: From :func:`prepare_geometry`.
        scan_index: ``(frames, 2)`` scan positions in steps; the sample is
            displaced by ``geometry.step @ scan_index[k]`` in frame ``k``.
        frame_gain: ``(frames,)`` gain of every frame; the amplitudes are
            divided by it.
        extracted: An extraction already solved for ``frames``. Supplying it
            makes reconstruction/corrections reuse that solve.
    """
    scan_index = np.asarray(scan_index, dtype=float).reshape(-1, 2)
    operator = geometry.operator
    params = geometry.params
    if frames is None:
        if extracted is None:
            raise ValueError("Placement-only reconstruction requires retained extraction")
        num_frames = int(extracted.amplitude.shape[0])
    else:
        frames = np.asarray(frames)
        num_frames = int(frames.shape[0])
        if extracted is None:
            extracted = operator.apply_device(frames, params.device)
    if scan_index.shape[0] != num_frames:
        raise ValueError(
            f"{num_frames} frames but {scan_index.shape[0]} scan positions"
        )
    if extracted.amplitude.shape[0] != num_frames:
        raise ValueError(
            f"{num_frames} frames but {extracted.amplitude.shape[0]} extracted rows"
        )
    valid = operator.valid

    gain = np.ones(num_frames)
    if frame_gain is not None:
        gain = np.asarray(frame_gain, dtype=float).reshape(num_frames)
    amplitudes = extracted.amplitude / gain[:, None]
    alpha = _shift_factor_to_use(geometry, scan_index)
    variance = None
    # Variance is only consumed by direct amplitude placement. Reassigned
    # images and diagnostic/background planes do not need the expensive
    # inverse-normal diagonal.
    if geometry.params.variance_weighting and alpha is None:
        variance = (
            (extracted.noise_sigma / gain)[:, None] ** 2
            * operator.variance_gain[None, valid]
        )
        variance = np.where(variance > 0, variance, np.nan)
        if not np.all(np.isfinite(variance)):
            variance = None

    if prepared_placement is None:
        placement_plan, owner = prepare_stack_placement(geometry, scan_index)
    else:
        placement_plan, owner = prepared_placement

    def placed(values: np.ndarray | None, with_variance: bool) -> PlacedImage | None:
        if values is None:
            return None
        return placement_plan.place(
            values[:, valid], variance=variance if with_variance else None
        )

    offsets, offset_share = None, None
    if geometry.params.cell_offsets == "seams":
        gx, gy = _raster_coordinates(geometry, scan_index)
        gx, gy = gx[:, valid], gy[:, valid]
        cells = place_nearest(gx, gy, amplitudes[:, valid], geometry.raster.shape)
        offsets, offset_share = fit_cell_offsets(
            cells.image, owner, operator.num_foci, return_share=True
        )
        amplitudes = amplitudes - offsets[None, :]
    elif geometry.params.cell_offsets != "off":
        raise ValueError(f"Unknown cell offsets {geometry.params.cell_offsets!r}")

    if alpha is None:
        amplitude = placed(amplitudes, True)
    else:
        if frames is None:
            raise ValueError("Reassignment needs the raw frames; run a full reconstruction")
        model = geometry.spot_model
        amplitude = reassign(
            frames, operator, model.x, model.y,
            scan_index @ geometry.step.T, geometry.raster, alpha,
            frame_gain=gain, focus_offset=offsets, extracted=extracted,
        )
    pinholes = None
    if geometry.params.pinhole_stack != "off":
        if frames is None:
            raise ValueError("Pinhole stacks need the raw frames; run a full reconstruction")
        if geometry.params.pinhole_stack not in ("raw", "shifted"):
            raise ValueError(
                f"Unknown pinhole stack {geometry.params.pinhole_stack!r}"
            )
        model = geometry.spot_model
        factor = geometry.shift_factor
        shift = None
        if geometry.params.pinhole_stack == "shifted":
            shift = alpha
            if shift is None and factor is not None:
                shift = _masked_reassignment(
                    (factor.alpha_x, factor.alpha_y), geometry, scan_index
                )
            if shift is None:
                shift = 0.0
        pinholes = pinhole_stack(
            frames, model.x[valid], model.y[valid],
            scan_index @ geometry.step.T, geometry.raster,
            radius=geometry.params.reach_sigma * model.shared_sigma,
            alpha=shift,
        )

    sharpened = None
    if geometry.params.sharpen_sigma_px:
        sharpened = wiener_sharpen(
            amplitude.image, geometry.params.sharpen_sigma_px,
            geometry.params.sharpen_regularization,
        )
    finite_noise = extracted.noise_sigma[np.isfinite(extracted.noise_sigma)]
    diagnostics = {
        "placement": amplitude.method,
        "shift_factor_used": alpha,
        "cell_offset_rms": None if offsets is None else float(np.std(offsets[valid])),
        "cell_offset_share": offset_share,
        "max_placement_residual": amplitude.max_residual,
        "holes": int(np.sum(~np.isfinite(amplitude.image))),
        "noise_sigma_mean": (
            float(np.mean(finite_noise)) if finite_noise.size else None
        ),
    }
    return StackReconstruction(
        amplitude=amplitude,
        background=placed(extracted.background, False),
        haze=placed(extracted.haze, False),
        noise_sigma=extracted.noise_sigma,
        extracted=extracted,
        owner=owner,
        sharpened=sharpened,
        pinholes=pinholes,
        geometry=geometry,
        diagnostics=diagnostics,
    )


def _choose_recorded_orientation(
    scores: dict[str, float],
    coverages: dict[str, Coverage],
) -> tuple[str, tuple[str, ...]]:
    """Choose a recorded scan orientation without letting image score
    override known one-cell topology.

    Coverage is a *validity filter*, not a general orientation score.  When
    every finite candidate has the same topology (the usual symmetric XY
    case), image/seam contrast decides exactly as before.  When at least one
    candidate covers the measured cell exactly once and another does not, the
    incomplete candidates are rejected and image contrast chooses only among
    the exact candidates.  If no candidate is exact, coverage is deliberately
    ignored rather than guessing that fewer holes means the right orientation.
    """
    finite = {name: score for name, score in scores.items() if np.isfinite(score)}
    if not finite:
        raise ValueError("No orientation produced an image")
    exact = tuple(
        name for name in finite
        if name in coverages and coverages[name].exactly_once
    )
    if exact and len(exact) < len(finite):
        eligible = {name: finite[name] for name in exact}
        rejected = tuple(name for name in finite if name not in eligible)
    else:
        eligible = finite
        rejected = ()
    return min(eligible, key=eligible.get), rejected


def reconstruct_scan(
    frames: np.ndarray,
    step: np.ndarray | None,
    scan_shape: tuple[int, int],
    params: PipelineParams | None = None,
    orientation: str | None = None,
    lattice: Lattice | None = None,
    localization: PatternLocalization | None = None,
    pixel_mask: np.ndarray | None = None,
    shift_factor: ShiftFactor | None = None,
    geometry: StackGeometry | None = None,
    scan_index: np.ndarray | None = None,
    gain_positions: tuple[np.ndarray, np.ndarray] | None = None,
    step_aspect: float | None = None,
    extracted: ExtractionResult | None = None,
    prepared_placement: tuple[PlacementPlan, np.ndarray] | None = None,
) -> StackReconstruction:
    """Reconstruct the frames of one raster scan, reading all it can from them.

    Args:
        frames: ``(num_fast * num_slow, rows, cols)`` in the order recorded.
        step: 2x2, the nominal camera-space vectors of one scan step along
            the camera's x and y, as columns: for a stage along the camera
            axes ``diag(step / pixel size)``. ``None`` when the pixel size
            is not known (see :func:`prepare_geometry`).
        scan_shape: ``(num_fast, num_slow)``.
        params: Pipeline parameters.
        orientation: Fast axis and directions, e.g. ``"-x+y"`` (see
            :func:`.scan_frame.raster_scan_index`); read from the data when
            ``None``.
        lattice: The illumination lattice, when already known.
        pixel_mask: ``(rows, cols)`` bool, ``False`` for camera pixels to
            leave out: hot pixels, or one half of a split for
            :mod:`.quality`.
        shift_factor: The shift factor, when already measured.
        geometry: The geometry of an earlier scan of the same recording
            (``result.geometry``). The scans of a time lapse are then
            reconstructed on one raster with one lattice, spot model and
            shift factor; only the gain of the frames and the offsets of the
            cells are read from every scan anew. ``params`` are taken from
            it.
        scan_index: ``(frames, 2)`` integer positions of the sample for
            every frame along the stage's two scan axes, in steps, as the
            acquisition layout records them. The layout says which frame is
            where along each stage axis and in which direction the axis
            runs; it does not say how the stage lies against the camera.
            That is still read from the data: ``orientation`` then names
            the stage-to-camera mapping (:func:`.scan_frame.orient_recorded_index`),
            chosen by smoothness when ``None``. ``step`` has the stage axes'
            steps as columns. Either axis may have one position: it is then
            not scanned, and the output raster has one pixel per focus
            column of the lattice along it (:func:`projected_axis_period`).
        gain_positions: With ``scan_index``, the ``(fast, slow)`` position
            of every frame in the order visited, for the gain of the frames
            (:func:`.frame_gain.fit_frame_gain`); ``scan_index`` itself
            otherwise.
        step_aspect: With no ``step``, the specified x step over the y
            step, along the scan axes (:func:`complete_step`). Used for
            both layout and manual contiguous-raster scans.
    """
    params = params or PipelineParams()
    frames = np.asarray(frames)
    num_fast, num_slow = int(scan_shape[0]), int(scan_shape[1])
    if frames.shape[0] != num_fast * num_slow:
        raise ValueError(
            f"{frames.shape[0]} frames do not make a scan of "
            f"{num_fast} x {num_slow} steps"
        )
    recorded = scan_index is not None
    if recorded:
        scan_index = np.rint(np.asarray(scan_index)).astype(int).reshape(-1, 2)
        if scan_index.shape[0] != frames.shape[0]:
            raise ValueError(
                f"{frames.shape[0]} frames but {scan_index.shape[0]} recorded "
                "scan positions"
            )
        if gain_positions is None:
            gain_positions = (scan_index[:, 0], scan_index[:, 1])
    if geometry is not None:
        params = geometry.params
        if shift_factor is None:
            shift_factor = geometry.shift_factor
    else:
        mean_frame = frames.mean(axis=0, dtype=np.float64)
        modulation_frame = (
            frames.var(axis=0, dtype=np.float64)
            if needs_modulation_frame(params) else None
        )
        first_index = (
            orient_recorded_index(scan_index, orientation or "+x+y") if recorded
            else raster_scan_index(num_fast, num_slow, orientation or "+x+y")
        )
        first_step = orient_step_columns(step, orientation or "+x+y") if recorded else step
        geometry = prepare_geometry(
            mean_frame, first_step, first_index, params,
            lattice=lattice, localization=localization, modulation_frame=modulation_frame,
            pixel_mask=pixel_mask,
            step_aspect=(_oriented_aspect(step_aspect, orientation or "+x+y")
                         if recorded else step_aspect),
        )
    operator = geometry.operator
    valid = operator.valid
    diagnostics = {}

    # One geometry-independent extraction backend for both the old Fast grid
    # and general lattices.  The returned result is host-readable for the
    # compact calibration/correction steps, while the expensive sparse solve
    # uses the selected device.
    if extracted is None:
        extracted = operator.apply_device(frames, params.device)
    elif extracted.amplitude.shape[0] != frames.shape[0]:
        raise ValueError(
            f"{frames.shape[0]} frames but {extracted.amplitude.shape[0]} extracted rows"
        )
    gain, gain_diagnostics = resolve_scan_frame_gain(
        extracted, valid, (num_fast, num_slow), gain_positions, params.frame_gain,
    )
    diagnostics.update(gain_diagnostics)
    amplitude = extracted.amplitude[:, valid]
    if gain is not None:
        amplitude = amplitude / gain[:, None]

    def assemble(index: np.ndarray) -> np.ndarray:
        gx, gy = _raster_coordinates(geometry, index)
        return place(
            gx[:, valid], gy[:, valid], amplitude, geometry.raster.shape,
            tolerance=np.inf,
        ).image

    if recorded:
        # The layout places the frames along the stage axes; how the stage
        # lies against the camera is read from the data, as for a raster:
        # every candidate mapping is a raster of its own, and the right
        # one is smooth across the borders of the cells.
        def oriented(name: str):
            camera_index = orient_recorded_index(scan_index, name)
            return camera_index, geometry_with_step(
                geometry, orient_step_columns(step, name), camera_index,
                aspect=_oriented_aspect(step_aspect, name),
            )

        if orientation is None:
            # Scored by the contrast of the cell borders along the scanned
            # axes (:func:`.quality.seam_contrast`), not by the roughness of
            # the whole image: a scan of one axis has one pixel per cell
            # along the other, and those differences, the same under every
            # mapping, would bury the seams.
            scores = {}
            candidates = {}
            focus = np.flatnonzero(valid)
            for name in ORIENTATIONS:
                camera_index, candidate = oriented(name)
                candidates[name] = (camera_index, candidate)
                gx, gy = _raster_coordinates(candidate, camera_index)
                gx, gy = gx[:, valid], gy[:, valid]
                image = place(
                    gx, gy, amplitude, candidate.raster.shape, tolerance=np.inf
                ).image
                owner = place_nearest(
                    gx, gy, np.broadcast_to(focus[None, :], gx.shape),
                    candidate.raster.shape,
                ).image
                owner = np.where(np.isfinite(owner), owner, -1).astype(np.int64)
                # Image axis 0 is the camera's y, 1 its x.
                axes = tuple(
                    1 - axis for axis in (0, 1)
                    if np.unique(camera_index[:, axis]).size > 1
                )
                scores[name] = seam_contrast(image, owner, axes)
            coverages = {
                name: candidate.coverage
                for name, (_camera_index, candidate) in candidates.items()
            }
            orientation, rejected = _choose_recorded_orientation(scores, coverages)
            finite = {name: score for name, score in scores.items() if np.isfinite(score)}
            eligible_scores = [
                score for name, score in finite.items() if name not in rejected
            ]
            # Mappings that differ only along an axis of one position give
            # the same image; the lead is over the next distinct image.
            ranked = sorted(set(np.round(eligible_scores, 12)))
            diagnostics["orientation_scores"] = scores
            diagnostics["orientation_topology"] = {
                name: {
                    "holes": int(coverages[name].holes),
                    "overlaps": int(coverages[name].overlaps),
                }
                for name in candidates
            }
            diagnostics["orientation_topology_rejected"] = rejected
            diagnostics["orientation_margin"] = (
                float((ranked[1] - ranked[0]) / max(ranked[-1] - ranked[0], 1e-30))
                if len(ranked) > 1 else 0.0
            )
            scan_index, geometry = candidates[orientation]
        else:
            scan_index, geometry = oriented(orientation)
        diagnostics["frames_placed_by"] = "acquisition layout"
    elif orientation is None:
        orientation, scores = choose_orientation(assemble, num_fast, num_slow)
        ranked = sorted(score for score in scores.values() if np.isfinite(score))
        diagnostics["orientation_scores"] = scores
        diagnostics["orientation_margin"] = (
            float((ranked[1] - ranked[0]) / max(ranked[-1] - ranked[0], 1e-30))
            if len(ranked) > 1 else 0.0
        )
    if not recorded:
        scan_index = raster_scan_index(num_fast, num_slow, orientation)
    geometry = replace(
        geometry, coverage=coverage(geometry.index_matrix, scan_index)
    )
    diagnostics["orientation"] = orientation

    if shift_factor is not None:
        geometry = replace(geometry, shift_factor=shift_factor)
        diagnostics["shift_factor"] = shift_factor.alpha
    elif params.reassignment == "auto" or params.pinhole_stack == "shifted":
        model = geometry.spot_model
        try:
            factor = measure_shift_factor(
                frames, model.x, model.y, scan_index @ geometry.step.T,
                geometry.raster,
            )
        except ValueError:
            factor = None
        geometry = replace(geometry, shift_factor=factor)
        if factor is not None:
            diagnostics["shift_factor"] = factor.alpha
            diagnostics["shift_factor_xy"] = (factor.alpha_x, factor.alpha_y)
            diagnostics["shift_factor_spread"] = factor.spread

    result = reconstruct_stack(
        frames, geometry, scan_index, frame_gain=gain, extracted=extracted,
        prepared_placement=prepared_placement,
    )
    geometry_diagnostics = dict(geometry.diagnostics)
    geometry_diagnostics.update(
        coverage_holes=geometry.coverage.holes,
        coverage_overlaps=geometry.coverage.overlaps,
    )
    diagnostics.update(result.diagnostics)
    return replace(
        result,
        geometry=replace(geometry, diagnostics=geometry_diagnostics),
        diagnostics=diagnostics,
    )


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
