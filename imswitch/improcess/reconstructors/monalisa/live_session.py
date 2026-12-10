"""MoNaLISA live streaming reconstruction session."""

import numpy as np

from imswitch.imcommon.model import initLogger
from imswitch.improcess.reconstructors.base import StreamingSession, StreamPlan

from .gauss_processor import (
    DEFAULT_GAUSSIAN_SIGMA_PX,
    make_fast_gauss_extractor,
    measure_spot_sigma,
)
from .localizer import localization_from_pattern
from .params import PRESET_LEGACY
from .canonical_result import MonalisaResult
from .scan_geometry import get_orientation
from .spot_settings import fwhm_to_sigma_px

try:
    import cupy as cp

    CUPY_AVAILABLE = True
except ImportError:
    CUPY_AVAILABLE = False
    cp = None



def directions_from_orientation(orientation: str) -> list[str]:
    """``['+'|'-', ...]`` per dialog axis (x, y, z, t) from a detected orientation.

    Orientation strings are ``"+x+y"``-style: each axis letter is preceded by
    its sign, in either order (``"+y-x"`` is a transposed candidate). Only the
    sign per axis is reported here; z and t are never mirrored by this path.
    """
    signs = {"x": "+", "y": "+"}
    for index, char in enumerate(orientation):
        if char in signs and index > 0 and orientation[index - 1] in "+-":
            signs[char] = orientation[index - 1]
    return [signs["x"], signs["y"], "+", "+"]


def expected_orientation_signs(layout) -> dict[str, str] | None:
    """Per-axis sign the recorded layout implies, or ``None`` without a layout.

    Derived from ``physical_orientation_flips`` -- the one place the layout's
    ``direction`` is interpreted -- for the ``scan_x``/``scan_y`` loops.
    """
    if layout is None:
        return None
    from imswitch.imcommon.model.acquisition_layout import physical_orientation_flips

    flips = physical_orientation_flips(layout)
    signs = {}
    for loop in layout.event_loops:
        if loop.kind == "scan_x":
            signs["x"] = "-" if loop.id in flips else "+"
        elif loop.kind == "scan_y":
            signs["y"] = "-" if loop.id in flips else "+"
    return signs or None


class MonalisaLiveSession(StreamingSession):
    """
    Streaming reconstruction session for MoNaLISA fast-Gauss live pipeline.

    Implements the StreamingSession contract for chunk-by-chunk reconstruction
    of MoNaLISA SIM data.
    """

    def __init__(self):
        self._logger = initLogger("MonalisaLiveSession")
        self.processor = None
        self.reconstructed = None
        self.nx_s = None
        self.ny_s = None
        self.nx_c = None
        self.ny_c = None
        self.num_linesteps = 1
        self.detected_orientation = None
        self.num_frames_per_condition = None
        self.num_frames_in_stack = None
        self.use_gpu = False
        self.bleaching_correction = False
        self._bleach_reference_energy = None
        self.name = ""
        self.scan_params = {}
        self.output_pixel_size_nm = None
        #: The grid this session assembles on (``LocalizationResult``), and
        #: where it came from: ``auto`` (localized afresh on this session's
        #: first stack, the live case) or ``explicit`` (the offline fast-Gauss
        #: path passing the widget's pattern).
        self.localization = None
        self.pattern_source = None
        # GPU streaming path: accumulate the in-flight timepoint's output on the
        # device and copy back to ``reconstructed`` only at the viewer-refresh
        # cadence (see result()) or when the timepoint rolls over. Frames arrive
        # in order so exactly one timepoint is ever "hot".
        self._hot_plane = None
        self._hot_time_index = 0
        self._hot_plane_dirty = False
        self._frame_inds_gpu = None
        # Timepoint currently being written; see live_plane().
        self._current_timepoint = 0
        # Set whenever the T axis grows. The existing streaming contract already
        # lets live_plane() return None to request a fresh whole-result snapshot;
        # use that once after a shape change, then resume cheap plane updates.
        self._full_result_required = False
        self._logical_output_count = 0

    @staticmethod
    def _geometry_from_recorded_layout(stack_info):
        """``(nx_s, ny_s, linesteps)`` for one recorded partition.

        Logical lapse extent deliberately does not come from
        ``placement.n_time``. A ``scanN`` partition correctly has one local time
        iteration even when its enclosing recording has many time partitions;
        that enclosing extent belongs to ``StackInfo.planned_timepoints``.

        ``None`` when there is no usable layout, or when an *inferred* one
        describes a frame order this path cannot assemble.

        This is the same resolved contract the offline path consumes, so live
        and batch reconstruction of one recording cannot disagree about the
        frame order -- and it is the resolver, not this module, that decides
        what the stage metadata means.

        The streaming path assembles one contiguous stack per timepoint;
        line-step conditions interleaved per line are part of that stack and
        are de-interleaved by ``num_linesteps``. A recording that *declares*
        anything else -- conditions laid out any other way, a reversed or
        serpentine fast axis, a gated detector, a Z loop -- is refused rather
        than silently reshaped into timepoints. The same shape merely
        *inferred* from legacy metadata is declined instead, so a file that
        used to open still opens through the older ladder below.
        """
        from imswitch.imcommon.model.acquisition_layout import UnconsumedLoopError

        from .coeffs_to_image import (
            linestep_conditions_interleave_per_line,
            placement_from_layout,
        )

        resolved = getattr(stack_info, "acquisition_layout", None)
        if resolved is None or not resolved.is_usable:
            return None
        layout = resolved.layout
        try:
            placement = placement_from_layout(layout)
        except UnconsumedLoopError as error:
            if resolved.is_authoritative:
                raise ValueError(str(error)) from error
            return None
        if placement is None:
            return None

        unsupported = []
        if (
            placement.n_conditions > 1
            and not linestep_conditions_interleave_per_line(layout)
        ):
            unsupported.append(
                f"{placement.n_conditions} line-step conditions that are not "
                f"interleaved per line"
            )
        if placement.slices > 1:
            unsupported.append(f"{placement.slices} Z slices")
        if any(rule.order != "forward" for rule in layout.traversal):
            unsupported.append("a reversed or serpentine fast axis")
        if layout.recorded_event_spans is not None:
            unsupported.append("a detector gated to part of the scan")
        if unsupported:
            if not resolved.is_authoritative:
                return None
            raise ValueError(
                "Fast Gauss MoNaLISA reassembles contiguous X/Y stacks and "
                "cannot represent " + ", ".join(unsupported) + ". Use the "
                "MoNaLISA reconstruction method, which places every frame by "
                "its recorded coordinate."
            )
        return (
            placement.cols,
            placement.rows,
            placement.n_conditions,
        )

    def _cross_check_orientation_against_layout(self, orientation, resolved) -> None:
        """Warn when the data-detected orientation contradicts the layout.

        The detection is authoritative for this path; the layout's sign is
        what every metadata-placing consumer uses, so a disagreement means
        either a mis-detection on a featureless first stack or a wrong
        ``isPositiveDirection`` in the setup file -- both worth a line in the
        log before the images from two methods come out mirrored.
        """
        layout = getattr(resolved, "layout", None)
        if layout is None or not getattr(resolved, "is_usable", False):
            return
        expected = expected_orientation_signs(layout)
        if not expected:
            return
        detected = dict(zip(("x", "y"), directions_from_orientation(orientation)[:2]))
        mismatched = [axis for axis, sign in expected.items() if detected.get(axis) != sign]
        if mismatched:
            self._logger.warning(
                f"Detected scan orientation {orientation!r} disagrees with the "
                f"recorded layout on axis {', '.join(mismatched)} (layout says "
                f"{expected}); using the detected orientation. If the layout is "
                f"right, check the first stack; if the detection is right, check "
                f"isPositiveDirection in the setup file."
            )

    def begin(self, init_obj, params: dict) -> StreamPlan:
        """
        Inspect the first frames, allocate state, and return the output plan.

        Args:
            init_obj: StreamInit object containing the first chunk and attrs.
            params: Parameter dict for the fast-Gauss path.

        Returns:
            StreamPlan describing the output shape and metadata.
        """
        self.name = init_obj.name
        data = init_obj.data
        attrs = init_obj.attrs

        self._validate_unified_live_params(params)
        explicit_use_gpu = params.get("use_gpu")
        self.use_gpu = (
            bool(explicit_use_gpu)
            if explicit_use_gpu is not None
            else str(params.get("device", "")).lower() == "gpu"
        )
        self.bleaching_correction = bool(params.get("bleaching_correction", False))
        self._bleach_reference_energy = None

        self._logger.info(f"Beginning live session for {self.name}")

        if data.ndim != 3:
            raise ValueError(f"Expected 3D data (frames, rows, cols), got shape {data.shape}")

        # Scan geometry may arrive either nested under an "ImswitchData" attr
        # (upstream Zarr layout) or flattened to top-level "ScanStage:*" /
        # "Rec:*" keys (ImSwitch2 ZarrLiveSource / Hdf5LiveSource flatten the
        # structured metadata groups). Accept both.
        imswitch_meta = attrs.get("ImswitchData") or attrs
        if "ScanStage:axis_startpos" not in imswitch_meta:
            raise ValueError(
                "Missing ScanStage scan-geometry attrs; cannot derive scan geometry"
            )

        try:
            axis_startpos = np.array(imswitch_meta["ScanStage:axis_startpos"]).flatten()
            axis_length = np.array(imswitch_meta["ScanStage:axis_length"]).flatten()
            axis_step_size = np.array(imswitch_meta["ScanStage:axis_step_size"]).flatten()
            self.num_linesteps = (
                self._coerce_positive_int(imswitch_meta.get("ScanTTL:n_linesteps"))
                or 1
            )
            step_x_nm, step_y_nm = self.scan_stage_step_size_nm(
                imswitch_meta, axis_step_size
            )
            # The resolver decides what the stage metadata means. The ladder
            # below re-derives the same thing with its own arithmetic and is
            # only for sources the resolver cannot describe.
            resolved_geometry = self._geometry_from_recorded_layout(
                init_obj.stack_info
            )
            if resolved_geometry is not None:
                (
                    self.nx_s,
                    self.ny_s,
                    recorded_linesteps,
                ) = resolved_geometry
                # The layout outranks the ScanTTL attribute it may have been
                # derived from for within-timepoint geometry only.
                self.num_linesteps = recorded_linesteps
            else:
                self.nx_s, self.ny_s = self._resolve_scan_steps(
                    axis_startpos,
                    axis_length,
                    axis_step_size,
                    imswitch_meta,
                    init_obj.stack_info,
                    data.shape[0],
                )
        except KeyError as e:
            raise ValueError(f"Missing required scan geometry key: {e}") from e

        self.num_frames_per_condition = self.nx_s * self.ny_s
        self.num_frames_in_stack = (
            self.num_frames_per_condition * self.num_linesteps
        )
        num_time_points = self._resolve_num_timepoints(
            imswitch_meta, init_obj.stack_info
        )
        num_output_conditions = num_time_points * self.num_linesteps

        self._logger.info(
            f"Scan geometry: nx_s={self.nx_s}, ny_s={self.ny_s}, "
            f"linesteps={self.num_linesteps}, "
            f"frames_per_stack={self.num_frames_in_stack}, timepoints={num_time_points}"
        )

        working_data = (
            self._apply_bleaching_correction(data)
            if self.bleaching_correction else data
        )

        loc_result = self._resolve_localization(working_data, params)
        self.localization = loc_result
        self.pattern_source = (
            "explicit" if params.get("_monalisa_pattern_params") else "auto"
        )
        self.nx_c = loc_result.nx_c
        self.ny_c = loc_result.ny_c

        self._logger.info(
            f"Localized: xp={loc_result.xp:.2f}, xo={loc_result.xo:.2f}, "
            f"yp={loc_result.yp:.2f}, yo={loc_result.yo:.2f}, "
            f"nx_c={loc_result.nx_c}, ny_c={loc_result.ny_c}"
        )

        self.processor = make_fast_gauss_extractor(
            loc_result.xp,
            loc_result.xo,
            loc_result.yp,
            loc_result.yo,
            loc_result.nx_c,
            loc_result.ny_c,
            self.nx_s,
            self.ny_s,
            loc_result.num_rows,
            loc_result.num_cols,
            gaussian_sigma_px=self._resolve_gaussian_sigma_px(params, working_data, loc_result),
            fit_background=self._resolve_fit_background(params),
            use_gpu=self.use_gpu,
        )
        # The device solve may have declined (no CuPy, or a factorization
        # that failed); everything downstream follows the extractor.
        self.use_gpu = bool(self.processor.use_gpu)

        orientation_indices = self._condition_frame_indices(0)
        manual_orientation = (
            str(params.get("orientation_mode", "Auto")) in ("Manual", "Setup default", "Recorded")
            and params.get("orientation")
        )
        if manual_orientation:
            orientation = str(manual_orientation)
            self._logger.info(f"Using manual scan orientation: {orientation}")
        elif (
            orientation_indices.size < self.num_frames_per_condition
            or working_data.shape[0] <= int(orientation_indices[-1])
        ):
            self._logger.warning(
                f"First chunk has only {working_data.shape[0]} frames, need {self.num_frames_in_stack} "
                f"for orientation detection; using default orientation '+x+y'"
            )
            orientation = "+x+y"
        else:
            # A contiguous nx*ny prefix mixes line-step conditions. Select one
            # complete condition from the interleaved first stack instead.
            chunk_for_orientation = working_data[orientation_indices]
            if self.use_gpu and CUPY_AVAILABLE:
                chunk_for_orientation = cp.array(chunk_for_orientation)
            proc_pixels = self.processor.process_chunk(chunk_for_orientation)
            orientation = get_orientation(
                loc_result.nx_c, loc_result.ny_c, self.nx_s, self.ny_s, proc_pixels
            )
            self._logger.info(f"Detected scan orientation: {orientation}")

        # Orientation is decided from the data, not from metadata: the eight
        # candidates already include every mirror, so a negative stage
        # direction is resolved here empirically and the layout's sign must
        # NOT be applied on top. The layout is a cross-check.
        self.detected_orientation = orientation
        self._cross_check_orientation_against_layout(
            orientation, getattr(init_obj.stack_info, "acquisition_layout", None)
        )

        self.processor.update_frame_inds(
            loc_result.nx_c, loc_result.ny_c, self.nx_s, self.ny_s, orientation
        )

        recon_rows = loc_result.ny_c * self.ny_s
        recon_cols = loc_result.nx_c * self.nx_s
        # The reconstructed pixel pitch is the scan step size: the recon buffer
        # is (ny_c*ny_s, nx_c*nx_s), with the ny_c/nx_c foci tiling adjacent
        # illumination periods and the ny_s/nx_s scan steps filling within each
        # period — so one output pixel == one scan step. (Dividing by the focus
        # count made the napari scale ~ny_c/nx_c too small.)
        self.output_pixel_size_nm = (step_y_nm, step_x_nm)

        self._logical_output_count = int(num_output_conditions)
        self.reconstructed = np.zeros(
            (1, 1, self._logical_output_count, 1, recon_rows, recon_cols),
            dtype=np.float32,
        )

        if self.use_gpu and CUPY_AVAILABLE:
            # One flat device plane for the current timepoint (same layout as
            # ``reconstructed[0, 0, t, 0].reshape(-1)``) plus a device copy of
            # the scatter map, so per-frame accumulation never leaves the GPU.
            self._hot_plane = cp.zeros(recon_rows * recon_cols, dtype=cp.float32)
            self._hot_time_index = 0
            self._hot_plane_dirty = False
            self._frame_inds_gpu = cp.asarray(self.processor.frame_inds)

        self.scan_params = {
            "dimensions": ["Right-Left", "Up-Down", "Back-Front", "Timepoints"],
            # What was actually used to assemble the image, not a placeholder.
            "directions": directions_from_orientation(orientation),
            "steps": [self.nx_s, self.ny_s, 1, num_output_conditions],
            "step_sizes": [float(step_x_nm), float(step_y_nm), 1.0, 1.0],
            "n_linesteps": self.num_linesteps,
            # This path assembles contiguous stacks: a unidirectional raster,
            # never a snake scan (a serpentine layout is refused above).
            "unidirectional": True,
        }

        self._logger.info(
            f"Allocated output buffer: shape {self.reconstructed.shape}, dtype {self.reconstructed.dtype}"
        )

        # begin() consumes the first chunk: scatter it into the output now so
        # the LiveReconstructionController's stream worker only pushes the
        # remaining chunks. The scatter is an idempotent index assignment, so a
        # caller that re-pushes these frames produces the same result.
        self.push(init_obj.data, 0, data.shape[0])

        out_shape = self.reconstructed.shape
        axis_labels = ["Dataset", "Base", "T", "Z", "Y", "X"]
        axis_scales = [1.0, 1.0, 1.0, 1.0, *self.output_pixel_size_nm]
        view_modes = []
        dtype = np.dtype(np.float32)

        return StreamPlan(
            out_shape=out_shape,
            axis_labels=axis_labels,
            view_modes=view_modes,
            dtype=dtype,
            scale_unit="nm",
            axis_scales=axis_scales,
        )

    def _ensure_output_capacity(self, required: int) -> bool:
        """Grow logical T extent/capacity instead of dropping valid later data.

        ``planned_timepoints`` is an allocation hint, not permission to reject
        a timepoint. The internal array grows geometrically, while the logical
        output extent grows exactly to the newest observed output index. A shape
        change requests one fresh whole-result snapshot; afterwards the existing
        single-plane live updates resume.
        """
        if self.reconstructed is None:
            return False
        required = max(1, int(required))
        old_capacity = int(self.reconstructed.shape[2])
        old_logical = int(self._logical_output_count or old_capacity)
        logical_grew = required > old_logical
        if logical_grew:
            self._logical_output_count = required
            self._full_result_required = True
            try:
                time_axis = self.scan_params["dimensions"].index("Timepoints")
                self.scan_params["steps"][time_axis] = required
            except (KeyError, ValueError, IndexError, TypeError):
                pass

        if required <= old_capacity:
            return logical_grew

        if self.use_gpu and CUPY_AVAILABLE:
            self._flush_hot_plane()

        new_capacity = max(required, old_capacity * 2)
        new_shape = list(self.reconstructed.shape)
        new_shape[2] = new_capacity
        grown = np.zeros(tuple(new_shape), dtype=self.reconstructed.dtype)
        grown[:, :, :old_capacity] = self.reconstructed
        self.reconstructed = grown

        self._logger.info(
            f"Expanded live output T capacity from {old_capacity} to {new_capacity} "
            f"(logical extent {self._logical_output_count})"
        )
        return True

    def push(self, chunk: np.ndarray, start: int, end: int) -> None:
        """
        Process raw frames in the half-open range [start:end].

        Args:
            chunk: Raw frame data (num_frames, rows, cols).
            start: Starting frame index.
            end: Ending frame index (exclusive).
        """
        if self.processor is None:
            raise RuntimeError("Session not initialized; call begin() first")

        offset = 0
        current_start = int(start)
        while offset < chunk.shape[0] and current_start < end:
            local_start = current_start % self.num_frames_in_stack
            frames_left_in_stack = self.num_frames_in_stack - local_start
            frames_left_in_chunk = chunk.shape[0] - offset
            segment_length = min(frames_left_in_stack, frames_left_in_chunk)
            if segment_length <= 0:
                break

            segment = chunk[offset:offset + segment_length]
            segment_start = current_start
            segment_end = segment_start + segment_length
            self._push_single_stack_chunk(segment, segment_start, segment_end)

            offset += segment_length
            current_start = segment_end

    def _push_single_stack_chunk(self, chunk: np.ndarray, start: int, end: int) -> None:
        """Scatter a chunk that is guaranteed not to cross a scan-stack boundary."""
        if self.bleaching_correction:
            chunk = self._apply_bleaching_correction(chunk)

        if self.num_linesteps == 1:
            # One condition per stack, so a chunk lands entirely inside one
            # output plane -- the invariant the GPU hot plane relies on.
            #
            # start/end are GLOBAL frame indices across timepoints (the lapse
            # source streams scan0, scan1, ... as one continuous range).
            # frame_inds is per-stack (length num_frames_in_stack), so derive
            # the timepoint from the global start and index frame_inds with
            # the LOCAL position within the stack.
            time_index = start // self.num_frames_in_stack
            self._ensure_output_capacity(time_index + 1)

            # The timepoint currently being filled; live_plane() hands this
            # one to the viewer. Frames arrive in order, so it only ever
            # moves forward.
            self._current_timepoint = time_index

            local_start = start % self.num_frames_in_stack
            local_end = local_start + (end - start)

            if self.use_gpu and CUPY_AVAILABLE:
                self._push_gpu(chunk, time_index, local_start, local_end)
                return

            proc_pixels = self.processor.process_chunk(chunk)
            pixel_indices = self.processor.frame_inds[local_start:local_end]
            flat_recon = self.reconstructed[0, 0, time_index, 0].reshape(-1)
            flat_recon[pixel_indices.ravel()] = proc_pixels.ravel()
            return

        # TODO: line-interleaved scans take a device->host copy per chunk.
        # The GPU hot plane cannot apply as written: it holds ONE device
        # plane and assumes a chunk touches one output plane, but here
        # consecutive frames alternate between num_linesteps planes, so it
        # would flush and zero on nearly every frame. Generalising it means
        # holding num_linesteps device planes keyed by output index and
        # flushing them when the acquisition index rolls over -- which also
        # needs live_plane() to say whether a "timepoint" is one condition
        # or the whole group.

        chunk_gpu = cp.array(chunk) if self.use_gpu and CUPY_AVAILABLE else chunk
        proc_pixels = self.processor.process_chunk(chunk_gpu)

        # Advanced-scan frames are grouped by repeated line, not by complete
        # condition image: [line0/A][line0/B][line1/A][line1/B] ...
        global_indices = np.arange(start, end, dtype=np.int64)
        local_indices = global_indices % self.num_frames_in_stack
        acquisition_indices = global_indices // self.num_frames_in_stack
        fast_indices = local_indices % self.nx_s
        expanded_lines = local_indices // self.nx_s
        linestep_indices = expanded_lines % self.num_linesteps
        middle_indices = expanded_lines // self.num_linesteps
        physical_indices = middle_indices * self.nx_s + fast_indices
        output_indices = acquisition_indices * self.num_linesteps + linestep_indices

        # live_plane() reads this; without it the viewer would sit on plane
        # 0 for the whole run. A valid later acquisition grows the output rather
        # than being discarded because the initial plan was short.
        if output_indices.size:
            max_output_index = int(output_indices.max())
            self._ensure_output_capacity(max_output_index + 1)
            self._current_timepoint = max_output_index

        for output_index in np.unique(output_indices):
            mask = output_indices == output_index
            pixel_indices = self.processor.frame_inds[physical_indices[mask]]
            flat_recon = self.reconstructed[0, 0, output_index, 0].reshape(-1)
            flat_recon[pixel_indices.ravel()] = proc_pixels[mask].ravel()

    def _condition_frame_indices(self, linestep: int) -> np.ndarray:
        """Return one condition's indices from a line-interleaved stack."""
        line_starts = (
            np.arange(self.ny_s, dtype=np.int64)
            * self.nx_s
            * self.num_linesteps
            + int(linestep) * self.nx_s
        )
        return (
            line_starts[:, np.newaxis]
            + np.arange(self.nx_s, dtype=np.int64)[np.newaxis, :]
        ).reshape(-1)

    def _push_gpu(
        self,
        chunk: np.ndarray,
        time_index: int,
        local_start: int,
        local_end: int,
    ) -> None:
        """Scatter a chunk into the on-device hot plane for ``time_index``.

        Only one timepoint is ever in flight (frames arrive in order), so a
        single device plane suffices: when the timepoint advances, flush the
        finished plane to the host buffer (one D2H) and zero it for reuse. The
        per-frame path stays entirely on the GPU -- no ``asnumpy`` here.
        """
        if time_index != self._hot_time_index:
            self._flush_hot_plane()
            self._hot_plane.fill(0)
            self._hot_time_index = time_index

        chunk_gpu = cp.asarray(chunk)
        proc_pixels = self.processor.process_chunk_gpu(chunk_gpu)
        pixel_indices = self._frame_inds_gpu[local_start:local_end]
        self._hot_plane[pixel_indices.ravel()] = proc_pixels.ravel()
        self._hot_plane_dirty = True

    def _flush_hot_plane(self) -> None:
        """Copy the current GPU hot plane back to the host buffer (one D2H).

        No-op unless the plane has unsynced writes. Driven at the viewer-refresh
        cadence via :meth:`result`, and once per timepoint on rollover.
        """
        if not self._hot_plane_dirty or self._hot_plane is None:
            return
        dst = self.reconstructed[0, 0, self._hot_time_index, 0]
        dst.reshape(-1)[:] = cp.asnumpy(self._hot_plane)
        self._hot_plane_dirty = False

    @staticmethod
    def _validate_unified_live_params(params: dict) -> None:
        """Reject unified options the legacy incremental Fast live path cannot honor.

        Patch 2 keeps the existing low-latency Fast live implementation. The
        fully general lattice/corrections live path is intentionally deferred;
        failing explicitly is safer than displaying an image reconstructed with
        options the user selected but the live path ignored.
        """
        if "preset" not in params:
            return
        if str(params.get("preset", "")) == PRESET_LEGACY:
            raise ValueError(
                "Legacy DLL mode is offline-only; use the separate classic "
                "reconstructor for offline processing."
            )
        if str(params.get("preset", "")) == "DLL-equivalent":
            raise ValueError("DLL-equivalent extraction is offline-only")
        if str(params.get("preset", "")) == "Full":
            raise ValueError(
                "Full mode is offline-only. Select Fast for streaming; "
                "the incremental engine may impose additional estimator limits."
            )
        # This older incremental engine uses a distinct rectangular Gauss
        # extractor. Never pretend it implements the selected new Local or
        # Joint extraction configuration; offline processing remains valid.
        if "estimator" in params:
            raise ValueError(
                "Selected Gaussian estimator/footprint is offline-only in the "
                "current streaming engine; use finite MoNaLISA reconstruction."
            )
        unsupported = []
        if params.get("intensity_correction", False):
            unsupported.append("Intensity correction")
        if params.get("cell_offsets", False):
            unsupported.append("Cell offsets")
        if str(params.get("reassignment", "off")).lower() != "off":
            unsupported.append("Reassignment")
        if str(params.get("placement_mode", "Auto")).lower() != "auto":
            unsupported.append("forced placement mode")
        if params.get("variance_weighting", False):
            unsupported.append("Variance weighting")
        if params.get("sharpen", False):
            unsupported.append("Sharpening")
        if (
            str(params.get("localization_mode", "Auto")) == "Manual"
            and str(params.get("stagger_axis", "None")).lower() != "none"
            and abs(float(params.get("stagger", 0.0))) > 1e-12
        ):
            unsupported.append("manual stagger")
        if unsupported:
            raise ValueError(
                "The current live MoNaLISA session supports the Fast-compatible "
                "rectangular path only; " + ", ".join(unsupported) +
                " require the general live pipeline planned for the live-integration pass."
            )

    def _resolve_gaussian_sigma_px(self, params: dict, frames=None, localization=None) -> float:
        """Spot width in pixels: measured on the frames when they are given
        (:func:`.gauss_processor.measure_spot_sigma`), else from the optical
        PSF as the classic path has it, ``PSF_FWHM_nm / (2.355 * pixel_size_nm)``."""
        # Unified manual/default spot width is authoritative. Auto keeps the
        # existing live measurement behavior until the general live pipeline
        # is introduced.
        if str(params.get("spot_width_mode", "")).lower().startswith("manual"):
            return fwhm_to_sigma_px(
                params.get("spot_fwhm", 220.0),
                params.get("spot_fwhm_unit", "nm"),
                params.get("pixel_size_nm"),
            )
        if frames is not None and localization is not None:
            measured = measure_spot_sigma(
                frames, localization.xp, localization.xo, localization.yp,
                localization.yo, localization.nx_c, localization.ny_c,
            )
            if measured is not None:
                nominal = self._resolve_gaussian_sigma_px(params)
                self._logger.info(
                    f"Spot width measured on the frames: {measured:.2f} px "
                    f"(the PSF FWHM parameter would give {nominal:.2f} px)"
                )
                return measured
            self._logger.warning(
                "The spot width could not be measured on the frames; using the "
                "PSF FWHM parameter"
            )
        fwhm_nm = params.get("psf_fwhm_nm")
        pixel_size_nm = params.get("pixel_size_nm")
        try:
            if fwhm_nm and pixel_size_nm and float(pixel_size_nm) > 0:
                return float(fwhm_nm) / (2.355 * float(pixel_size_nm))
        except (TypeError, ValueError):
            pass
        return DEFAULT_GAUSSIAN_SIGMA_PX

    @property
    def pattern_params(self) -> dict | None:
        """The grid in the parameter widget's terms (row/col offset and period,
        in pixels), or ``None`` before :meth:`begin`."""
        loc = self.localization
        if loc is None:
            return None
        return {
            "row_offset": float(loc.yo),
            "col_offset": float(loc.xo),
            "row_period": float(loc.yp),
            "col_period": float(loc.xp),
        }

    @staticmethod
    def _resolve_localization(data: np.ndarray, params: dict):
        """Use explicit widget pattern params when provided; otherwise localize.

        Live reconstruction intentionally uses automatic localization on the
        incoming data. Offline fast-Gauss reconstruction sets
        ``_monalisa_pattern_params`` so it follows the parameter widget in the
        same way as the full SignalExtractor path.
        """
        if str(params.get("localization_mode", "Auto")) == "Manual":
            return localization_from_pattern(
                row_offset=float(params["manual_offset_y_px"]),
                col_offset=float(params["manual_offset_x_px"]),
                row_period=float(params["manual_period_y_px"]),
                col_period=float(params["manual_period_x_px"]),
                num_rows=data.shape[-2],
                num_cols=data.shape[-1],
            )
        pattern = params.get("_monalisa_pattern_params")
        if pattern:
            return localization_from_pattern(
                row_offset=pattern["row_offset"],
                col_offset=pattern["col_offset"],
                row_period=pattern["row_period"],
                col_period=pattern["col_period"],
                num_rows=data.shape[-2],
                num_cols=data.shape[-1],
            )
        return MonalisaLiveSession._detect_grid(data, params)

    @staticmethod
    def _detect_grid(data: np.ndarray, params: dict):
        """Auto localization of the live grid on the incoming stack.

        The live extractor represents an axis-aligned rectangular grid only,
        so the fast axis-aligned detector is always tried first: tens of
        milliseconds on a full frame, and sub-0.01 px on a clean pattern.
        It falls back to the general 2D detector when the frame shows a
        tilted or staggered pattern; a result that is still not an
        axis-aligned rectangle is refused with its measured geometry. The
        period band and expected period come from ``localization_settings``.
        """
        from .localization_settings import DETECTION_AXIS_ALIGNED, LocalizationSettings
        from .pattern_detection import detect_pattern

        frames = np.asarray(data)
        image = frames.mean(axis=0, dtype=np.float64) if frames.ndim == 3 else frames.astype(float)
        if image.ndim != 2:
            raise ValueError(f"Expected 2D or 3D frames, got {frames.ndim}D")
        settings = LocalizationSettings.from_dict(params.get("localization_settings"))
        low, high = settings.period_band_px()
        detection = detect_pattern(
            image,
            detection=DETECTION_AXIS_ALIGNED,
            min_period=low, max_period=high,
            num_candidate_peaks=int(settings.num_candidate_peaks),
            min_peak_significance=float(settings.min_peak_significance),
        )
        if detection.fell_back:
            initLogger("MonalisaLiveSession").warning(
                f"Live localization: {detection.describe()}"
            )
        try:
            xp, xo, yp, yo = detection.lattice.to_grid_params(tol=0.02)
        except ValueError as exc:
            raise ValueError(
                "Live MoNaLISA reconstruction needs an axis-aligned rectangular "
                f"pattern: {exc}. Reconstruct the recording offline instead."
            ) from exc
        return localization_from_pattern(
            row_offset=yo, col_offset=xo, row_period=yp, col_period=xp,
            num_rows=image.shape[0], num_cols=image.shape[1],
        )

    @staticmethod
    def _resolve_fit_background(params: dict) -> bool:
        """Whether to fit a constant background (False = pure matched filter)."""
        bg = str(params.get("background", params.get("bg_modelling", "Constant"))).strip().lower()
        return bg not in ("no background", "none")

    def _resolve_num_timepoints(self, metadata: dict, stack_info) -> int:
        """Resolve a positive timepoint count from recorder metadata.

        Some legacy files store missing lapse metadata as the literal string
        ``"null"``. Treat those values as absent instead of letting them reach
        the output-buffer shape.
        """
        planned = self._coerce_positive_int(
            getattr(stack_info, "planned_timepoints", None)
        )
        if planned is not None:
            return planned

        for key in ("recording:num_timepoints", "Rec:LapseTime"):
            timepoints = self._coerce_positive_int(metadata.get(key))
            if timepoints is not None:
                return timepoints

        expected_frames = self._coerce_positive_int(
            getattr(stack_info, "expected_frames", None)
        )
        if expected_frames is not None and self.num_frames_in_stack:
            return max(1, int(np.ceil(expected_frames / self.num_frames_in_stack)))

        return 1

    def _resolve_scan_steps(
        self,
        axis_startpos: np.ndarray,
        axis_length: np.ndarray,
        axis_step_size: np.ndarray,
        metadata: dict,
        stack_info,
        init_frame_count: int,
    ) -> tuple[int, int]:
        """Resolve X/Y scan positions, accepting both scan-size conventions.

        Live ImControl metadata stores ``axis_length`` as a physical scan size
        (positions = length / step). The offline adapter historically writes an
        endpoint-style length (positions = (length - start) / step + 1). Use
        the known first-stack frame count to choose the convention that matches
        the actual data.
        """
        if axis_startpos.size < 2 or axis_length.size < 2 or axis_step_size.size < 2:
            raise ValueError("ScanStage axis metadata must contain at least X and Y")

        stack_frames = self._resolve_frames_per_stack(
            metadata,
            stack_info,
            init_frame_count,
        )
        ttl_steps = self._scan_steps_from_ttl(metadata)
        if ttl_steps is not None:
            return ttl_steps

        candidates = []

        size_steps = self._scan_steps_from_size(axis_length, axis_step_size)
        if size_steps is not None:
            candidates.append(size_steps)

        endpoint_steps = self._scan_steps_from_endpoint(
            axis_startpos, axis_length, axis_step_size
        )
        if endpoint_steps is not None:
            candidates.append(endpoint_steps)

        unique_candidates = []
        for candidate in candidates:
            if candidate not in unique_candidates:
                unique_candidates.append(candidate)

        if stack_frames is not None:
            for nx_s, ny_s in unique_candidates:
                if nx_s * ny_s * self.num_linesteps == stack_frames:
                    return nx_s, ny_s

        if unique_candidates:
            return unique_candidates[-1]

        raise ValueError("Could not derive MoNaLISA scan dimensions")

    @staticmethod
    def _scan_steps_from_ttl(metadata: dict) -> tuple[int, int] | None:
        nx_s = MonalisaLiveSession._coerce_positive_int(metadata.get("ScanTTL:Nx"))
        ny_s = MonalisaLiveSession._coerce_positive_int(metadata.get("ScanTTL:Ny"))
        if nx_s is None or ny_s is None:
            return None
        return nx_s, ny_s

    @staticmethod
    def _scan_steps_from_size(
        axis_length: np.ndarray,
        axis_step_size: np.ndarray,
    ) -> tuple[int, int] | None:
        try:
            dx, dy = float(axis_step_size[0]), float(axis_step_size[1])
            if dx == 0.0 or dy == 0.0:
                return None
            nx_s = max(1, int(np.ceil(abs(float(axis_length[0])) / abs(dx))))
            ny_s = max(1, int(np.ceil(abs(float(axis_length[1])) / abs(dy))))
            return nx_s, ny_s
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _scan_steps_from_endpoint(
        axis_startpos: np.ndarray,
        axis_length: np.ndarray,
        axis_step_size: np.ndarray,
    ) -> tuple[int, int] | None:
        try:
            dx, dy = float(axis_step_size[0]), float(axis_step_size[1])
            if dx == 0 or dy == 0:
                return None
            nx_s = max(
                1,
                int(np.ceil(abs(float(axis_length[0]) - float(axis_startpos[0])) / abs(dx))) + 1,
            )
            ny_s = max(
                1,
                int(np.ceil(abs(float(axis_length[1]) - float(axis_startpos[1])) / abs(dy))) + 1,
            )
            return nx_s, ny_s
        except (TypeError, ValueError):
            return None

    def _resolve_frames_per_stack(
        self,
        metadata: dict,
        stack_info,
        init_frame_count: int,
    ) -> int | None:
        for value in (
            metadata.get("recording:frames_per_stack"),
            getattr(stack_info, "frames_per_stack", None),
            init_frame_count,
        ):
            frames = self._coerce_positive_int(value)
            if frames is not None:
                return frames
        return None

    @staticmethod
    def scan_stage_step_size_nm(
        metadata: dict, axis_step_size: np.ndarray
    ) -> tuple[float, float]:
        """Return X/Y ScanStage step sizes in nanometers.

        ImControl scan widgets store ``ScanStage:axis_step_size`` in
        micrometers. The improcess scan-parameter dialog stores its
        ``step_sizes`` in nanometers, so callers that adapt dialog values into
        ScanStage metadata can set ``ScanStage:axis_step_size_unit = "nm"`` to
        bypass this conversion.
        """
        if axis_step_size.size < 2:
            raise ValueError("ScanStage axis_step_size must contain X and Y")

        return (
            MonalisaLiveSession._physical_step_to_nm(
                axis_step_size[0],
                MonalisaLiveSession._scan_stage_step_unit(metadata, 0),
            ),
            MonalisaLiveSession._physical_step_to_nm(
                axis_step_size[1],
                MonalisaLiveSession._scan_stage_step_unit(metadata, 1),
            ),
        )

    @staticmethod
    def _scan_stage_step_unit(metadata: dict, axis_index: int) -> str:
        for key in (
            "ScanStage:axis_step_size_unit",
            "ScanStage:axis_step_unit",
            "ScanStage:unit",
        ):
            unit = metadata.get(key)
            if unit is None:
                continue
            if isinstance(unit, (list, tuple, np.ndarray)):
                values = np.asarray(unit, dtype=object).flatten()
                if values.size == 0:
                    continue
                unit = values[min(axis_index, values.size - 1)]
            if isinstance(unit, (bytes, np.bytes_)):
                unit = unit.decode(errors="ignore")
            text = str(unit).strip()
            if text:
                return text
        return "um"

    @staticmethod
    def _physical_step_to_nm(value, unit: str) -> float:
        step = float(value)
        text = str(unit).strip().lower()
        text = text.replace("\u00b5", "u").replace("\u03bc", "u")
        if text in {"nm", "nanometer", "nanometers"} or "nano" in text:
            return step
        if (
            text in {"um", "micrometer", "micrometers", "micron", "microns"}
            or "micro" in text
        ):
            return step * 1000.0
        return step * 1000.0

    @staticmethod
    def _coerce_positive_int(value) -> int | None:
        """Return a positive integer, or None for missing/null-ish metadata."""
        if value is None:
            return None

        if isinstance(value, (list, tuple, np.ndarray)):
            array = np.asarray(value).flatten()
            if array.size != 1:
                return None
            value = array[0]

        if isinstance(value, (bytes, np.bytes_)):
            value = value.decode(errors="ignore")

        if isinstance(value, str):
            text = value.strip()
            if text.lower() in {"", "null", "none", "nan", "n/a", "na"}:
                return None
            value = text

        try:
            number = float(value)
        except (TypeError, ValueError):
            return None

        if not np.isfinite(number) or number <= 0:
            return None
        return max(1, int(number))

    def _apply_bleaching_correction(self, chunk: np.ndarray) -> np.ndarray:
        """
        Apply the MoNaLISA frame-energy bleaching correction to live frames.

        This mirrors the offline reconstructor's power-1 energy normalization,
        ``E_0 / E_i``, while keeping the first frame's raw energy as the
        reference across later live chunks.
        """
        corrected = chunk.astype(np.float32, copy=True)
        if corrected.shape[0] == 0:
            return corrected

        energies = np.sum(corrected, axis=(1, 2), dtype=np.float64)
        if self._bleach_reference_energy is None:
            self._bleach_reference_energy = float(energies[0])

        reference_energy = self._bleach_reference_energy
        if reference_energy <= 0:
            return corrected

        safe_energies = np.where(energies > 0, energies, reference_energy)
        scale = reference_energy / safe_energies
        return corrected * scale[:, np.newaxis, np.newaxis].astype(np.float32)

    def live_plane(self) -> tuple[int, np.ndarray] | None:
        """The in-flight timepoint's slice, copied, for an incremental redraw.

        Costs one plane (``Y*X`` floats) instead of the whole growing volume
        that :meth:`result` copies, so the per-refresh cost stays flat as the
        timelapse gets longer.

        On the GPU path the device hot plane is synced first, so the returned
        slice includes everything reconstructed so far for this timepoint.
        """
        if self.reconstructed is None:
            return None
        if self._full_result_required:
            # The viewer's existing result buffer cannot be resized by a single
            # plane assignment. Returning None asks the generic worker to emit a
            # whole snapshot, which replaces the same live result entry.
            return None

        if self.use_gpu and CUPY_AVAILABLE:
            self._flush_hot_plane()

        index = self._current_timepoint
        if not 0 <= index < self._logical_output_count:
            return None
        # Keep every axis (T has length 1) so the viewer can assign this
        # straight into the matching slice of its own buffer.
        return index, self.reconstructed[:, :, index:index + 1].copy()

    def result(self) -> MonalisaResult:
        """
        Return a snapshot of the current reconstruction.

        Returns:
            MonalisaResult wrapping the current output buffer.
        """
        if self.reconstructed is None:
            raise RuntimeError("Session not initialized; call begin() first")

        # GPU path: the in-flight timepoint lives on the device -- sync it back
        # here so the snapshot is current. This call is the viewer-cadence D2H
        # (the process worker throttles result() to viewer_update_interval_s).
        if self.use_gpu and CUPY_AVAILABLE:
            self._flush_hot_plane()

        result = MonalisaResult(
            name=self.name,
            data=self.reconstructed[:, :, :self._logical_output_count].copy(),
            scan_params=self.scan_params,
            axis_labels=["Dataset", "Base", "T", "Z", "Y", "X"],
            output_pixel_size_nm=self.output_pixel_size_nm,
        )
        self._full_result_required = False
        return result

    def close(self) -> None:
        """Free optional GPU resources."""
        if self.use_gpu and CUPY_AVAILABLE:
            self.processor = None
            self._hot_plane = None
            self._frame_inds_gpu = None
            cp.get_default_memory_pool().free_all_blocks()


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
