"""From an overview's segmentation to a regions plan: what ``scan-regions`` plans.

Qt-free. The mask of an overview (a labels result or a boolean array, pixel
centres at integer ``(row, column)``, rows along coordinate column 0 and
columns along column 1, exactly as the points of the pipeline's ``transform``
step) is carried into scanner micrometres by the *same* calibration object the
``transform`` step applies to points (``transform.apply``, in the direction
:func:`~imswitch.imcommon.model.smartpipeline.transforms.oriented` picks for
the frames): three pixel centres are mapped, the map is taken as an affine
(and checked on two more pixels; a calibration that is not affine over the
overview is refused), and the mask is resampled onto a scanner-aligned grid of
the scan pixel by nearest neighbour. Nothing else is assumed about the
geometry, so a scale, a flip, a swap of axes, an offset and a rotation are all
handled the same way the points are.

Limits and bounds are read from the setup's positioners the way
``NidaqScanEngine`` reads them: ``maxVelocityUmPerUs`` / ``maxAccelerationUmPerUs2`` from
``managerProperties``, and the reachable range as ``minVolt`` / ``maxVolt``
times ``conversionFactor`` (the engine's ``_volts`` divides a position by the
factor and compares the volts with the range; a ``Mock`` positioner is not
range-checked by the engine and so has no bounds here).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np


class ScanRegionsError(ValueError):
    """The overview, the calibration or the setup do not allow a regions scan; the message says why."""


@dataclass(frozen=True)
class GridAffine:
    """``um = pixels @ matrix.T + offset``: pixel ``(row, column)`` to scanner
    ``(axis 0, axis 1)`` micrometres."""

    matrix: np.ndarray
    offset: np.ndarray
    source_frame: str = ""
    target_frame: str = ""
    transform_id: str = ""

    def apply(self, pixels) -> np.ndarray:
        return np.asarray(pixels, dtype=float) @ self.matrix.T + self.offset

    def inverse(self, um) -> np.ndarray:
        return (np.asarray(um, dtype=float) - self.offset) @ np.linalg.inv(self.matrix).T

    @property
    def pixel_um(self) -> tuple[float, float]:
        """The overview pixel's size along its rows and its columns, in µm."""
        return float(np.linalg.norm(self.matrix[:, 0])), float(np.linalg.norm(self.matrix[:, 1]))

    def record(self) -> dict:
        return {"transform": self.transform_id, "from": self.source_frame, "to": self.target_frame,
                "matrix_um_per_px": self.matrix.tolist(), "offset_um": self.offset.tolist(),
                "convention": "um[axis0, axis1] = matrix @ (row, column) + offset; pixel centres at integers"}


def mask_of(value) -> np.ndarray:
    """A 2-D boolean mask from a labels result, a label image or a boolean array (non-zero = region)."""
    data = getattr(value, "data", value)
    if data is None or isinstance(value, (str, bytes)):
        raise ScanRegionsError("Scan regions needs a mask: wire a labels result (a segmentation) into it.")
    array = np.asarray(data)
    if array.ndim != 2:
        raise ScanRegionsError(f"Scan regions takes a 2-D mask; the input has {array.ndim} dimensions.")
    if array.dtype.kind not in "biuf":
        raise ScanRegionsError(f"Scan regions needs a labels or boolean mask, not dtype {array.dtype}.")
    return array != 0


def grid_affine(transform, shape: Sequence[int], context: Mapping[str, Any] | None = None, *,
                tolerance_um: float = 1e-6) -> GridAffine:
    """The affine map of an overview's pixel grid through ``transform`` (the
    pipeline's calibration object, already in the direction to use).

    Raises :class:`ScanRegionsError` when a pixel of the grid is outside a
    field-limited calibration, or the map is not affine on the grid."""
    from imswitch.imcommon.model.smartpipeline.transforms import apply_masked

    rows, cols = int(shape[0]), int(shape[1])
    span_r, span_c = float(max(rows - 1, 1)), float(max(cols - 1, 1))
    probes = np.array([[0.0, 0.0], [0.0, span_c], [span_r, 0.0],            # fit
                       [span_r, span_c], [span_r / 2, span_c / 2]])         # check
    mapped, valid = apply_masked(transform, probes, dict(context or {}))
    if not valid.all():
        raise ScanRegionsError(f"The overview reaches outside the field calibration {transform.id!r} is valid on.")
    mapped = np.asarray(mapped, dtype=float)[:, :2]
    matrix = np.column_stack([(mapped[2] - mapped[0]) / span_r, (mapped[1] - mapped[0]) / span_c])
    if abs(np.linalg.det(matrix)) < 1e-12:
        raise ScanRegionsError(f"Calibration {transform.id!r} maps the overview onto a line, not an area.")
    grid = GridAffine(matrix, mapped[0].copy(), str(getattr(transform, "source_frame", "")),
                      str(getattr(transform, "target_frame", "")), str(getattr(transform, "id", "")))
    residual = float(np.abs(grid.apply(probes[3:]) - mapped[3:]).max())
    scale = float(np.abs(mapped).max()) or 1.0
    if residual > max(tolerance_um, 1e-6 * scale):
        raise ScanRegionsError(f"Calibration {transform.id!r} is not an affine map over the overview "
                               f"(off by {residual:.3g} µm); Scan regions maps a mask by an affine only.")
    return grid


def scanner_mask(mask: np.ndarray, affine: GridAffine, pixel_um: float, margin_px: int = 1):
    """``(mask_on_scan_grid, first_um, grid)``: ``mask`` resampled by nearest
    neighbour onto a scanner-aligned grid of ``pixel_um``, then dilated by
    ``margin_px`` scan pixels (8-connected, the grid's edge clips it).

    The grid covers the overview's footprint (its pixel edges, mapped). Rows
    run along scanner axis 0, columns along axis 1; ``first_um`` is the centre
    of pixel (0, 0) as ``(axis 1, axis 0)`` -- x first -- as ``plan_regions``
    takes it."""
    from scipy import ndimage

    rows, cols = mask.shape
    if not (np.isfinite(pixel_um) and pixel_um > 0):
        raise ScanRegionsError("The scan pixel must be a positive size in µm.")
    corners = affine.apply([[-0.5, -0.5], [-0.5, cols - 0.5], [rows - 0.5, -0.5], [rows - 0.5, cols - 0.5]])
    low, high = corners.min(axis=0), corners.max(axis=0)
    n0, n1 = (max(int(np.ceil((high[k] - low[k]) / pixel_um - 1e-9)), 1) for k in (0, 1))
    if n0 * n1 > 64_000_000:
        raise ScanRegionsError(f"A scan grid of {n0} x {n1} pixels is too large: use a coarser scan pixel.")
    a0 = low[0] + (np.arange(n0) + 0.5) * pixel_um
    a1 = low[1] + (np.arange(n1) + 0.5) * pixel_um
    um = np.stack(np.meshgrid(a0, a1, indexing="ij"), axis=-1).reshape(-1, 2)
    source = np.rint(affine.inverse(um)).astype(np.int64)
    inside = (source[:, 0] >= 0) & (source[:, 0] < rows) & (source[:, 1] >= 0) & (source[:, 1] < cols)
    out = np.zeros(n0 * n1, dtype=bool)
    out[inside] = mask[source[inside, 0], source[inside, 1]]
    out = out.reshape(n0, n1)
    if margin_px > 0 and out.any():
        out = ndimage.binary_dilation(out, structure=np.ones((3, 3), bool), iterations=int(margin_px))
    return out, (float(a1[0]), float(a0[0])), {"shape": [n0, n1], "first_um_axis0_axis1": [float(a0[0]), float(a1[0])],
                                               "pixel_um": float(pixel_um)}


def scanner_limits(setup_info, devices: Sequence[str]):
    """``(limits, bounds_um)`` of the scanners ``devices`` as the Nidaq scan engine reads them.

    ``limits[device]`` = ``{'maxVelocityUmPerUs', 'maxAccelerationUmPerUs2'}`` from the positioner's
    ``managerProperties`` (µm/µs, µm/µs²; a missing one stays missing and
    the planner refuses it). ``bounds_um[device]`` = ``(minVolt, maxVolt) *
    conversionFactor`` sorted; absent for a ``Mock`` positioner or one with
    neither voltage declared (the engine does not range-check those); a
    missing ``conversionFactor`` is refused (the engine cannot make volts of
    it)."""
    positioners = getattr(setup_info, "positioners", None) or {}
    limits, bounds = {}, {}
    for device in devices:
        info = positioners.get(device)
        if info is None:
            raise ScanRegionsError(f"The setup has no positioner {device!r} to scan with.")
        props = getattr(info, "managerProperties", None) or {}
        limits[device] = {k: props.get(k) for k in ("maxVelocityUmPerUs", "maxAccelerationUmPerUs2")}
        if "Mock" in str(device):
            continue
        low, high = props.get("minVolt"), props.get("maxVolt")
        if low is None and high is None:
            continue
        factor = props.get("conversionFactor")
        try:
            factor = float(factor)
        except (TypeError, ValueError):
            factor = float("nan")
        if not np.isfinite(factor) or factor == 0:
            raise ScanRegionsError(f"{device} declares conversionFactor {props.get('conversionFactor')!r}, "
                                   "not a finite non-zero number of µm per volt: its path cannot be made into volts.")
        ends = [(-np.inf if low is None else float(low) * factor), (np.inf if high is None else float(high) * factor)]
        bounds[device] = tuple(sorted(ends))
    return limits, bounds


def plan_from_overview(value, transform, *, devices: Sequence[str], setup_info, dwell_s: float,
                       pixel_um: float = 0.0, fast_axis: str = "auto", min_pixels: int = 1,
                       margin_px: int = 1, context: Mapping[str, Any] | None = None):
    """Plan a regions scan from an overview's segmentation.

    ``devices`` = the positioners of coordinate columns 0 and 1 (the action's
    ``axes``, ``["Y", "X"]``). ``pixel_um`` 0 = the overview's own pixel (the
    smaller of its two). Returns ``(plan, record)``; ``record`` is the
    provenance (mapping, grid, scan pixel, plan summary). Raises
    :class:`ScanRegionsError` -- the planner's ``RegionPlanError`` message
    passes through."""
    from imswitch.imcontrol.model.scan_program.regions import RegionPlanError, plan_regions

    if len(devices) != 2:
        raise ScanRegionsError("Scan regions scans two axes: 'axes' names the positioners of the mask's rows and columns.")
    mask = mask_of(value)
    if not mask.any():
        raise ScanRegionsError("The mask has no region to scan.")
    affine = grid_affine(transform, mask.shape, context)
    pixel = float(pixel_um) if pixel_um and float(pixel_um) > 0 else min(affine.pixel_um)
    scan_mask, first_um, grid = scanner_mask(mask, affine, pixel, int(margin_px))
    if not scan_mask.any():
        raise ScanRegionsError("No region is left on the scan grid: the scan pixel is coarser than every region.")
    y_device, x_device = str(devices[0]), str(devices[1])
    limits, bounds = scanner_limits(setup_info, (x_device, y_device))
    try:
        plan = plan_regions(scan_mask, first_um=first_um, pixel_um=pixel, dwell_s=dwell_s,
                            devices=(x_device, y_device), limits=limits, fast_axis=fast_axis,
                            min_pixels=int(min_pixels), bounds_um=bounds or None)
    except Exception as exc:  # noqa: BLE001 - RegionPlanError and its parent: the message is the reason
        if isinstance(exc, RegionPlanError) or type(exc).__name__ in ("RegionPlanError", "ProgramError"):
            raise ScanRegionsError(str(exc)) from exc
        raise
    record = {"mapping": affine.record(), "overview_shape": list(mask.shape), "overview_pixels": int(mask.sum()),
              "scan_grid": grid, "scan_pixel_um": pixel, "margin_px": int(margin_px),
              "x_device": x_device, "y_device": y_device,
              # an end the setup leaves open is null, so the record stays strict JSON
              "bounds_um": {k: [float(e) if np.isfinite(e) else None for e in v] for k, v in bounds.items()},
              "summary": {k: v for k, v in plan.summary.items() if k != "limits"}}
    return plan, record


__all__ = ["GridAffine", "ScanRegionsError", "grid_affine", "mask_of", "plan_from_overview", "scanner_limits",
           "scanner_mask"]
