"""Tests for MoNaLISA live streaming reconstruction."""

import numpy as np
import pytest
import zarr

from imswitch.imcontrol.model.managers.RecordingManager import ZarrStorer
from imswitch.improcess.live import InMemoryStackWrapper, ZarrLiveSource
from imswitch.improcess.reconstructors.base import StackInfo, StreamInit, StreamingSession
from imswitch.improcess.reconstructors.monalisa import MonalisaReconstructor
from imswitch.improcess.reconstructors.monalisa.live_session import MonalisaLiveSession
from imswitch.improcess._test._monalisa_synthetic import make_scan
from imswitch.improcess.reconstructors.monalisa.gauss_processor import (
    CUPY_AVAILABLE,
    FastGaussExtractor,
    make_fast_gauss_extractor,
)


@pytest.fixture
def synthetic_stack():
    """Create a synthetic MoNaLISA-like stack with scan geometry."""
    nx_s, ny_s = 10, 10
    num_rows, num_cols = 100, 100
    num_frames = nx_s * ny_s

    dx, dy = 50.0, 50.0
    x0, y0, z0 = 0.0, 0.0, 0.0
    x1, y1 = (nx_s - 1) * dx, (ny_s - 1) * dy

    rng = np.random.default_rng(12345)
    stack = rng.integers(50, 150, size=(num_frames, num_rows, num_cols), dtype=np.uint16)

    xp, yp = 10.0, 10.0
    xo, yo = 5.0, 5.0
    nx_c = int(np.ceil((num_cols - xo) / xp))
    ny_c = int(np.ceil((num_rows - yo) / yp))

    for i in range(num_frames):
        x_offset = (i % nx_s) * 0.5
        y_offset = (i // nx_s) * 0.5
        for ix in range(nx_c):
            for iy in range(ny_c):
                xc = int(xo + ix * xp + x_offset)
                yc = int(yo + iy * yp + y_offset)
                if 0 <= xc < num_cols and 0 <= yc < num_rows:
                    stack[i, yc, xc] += 100

    attrs = {
        "ImswitchData": {
            "ScanStage:axis_startpos": [x0, y0, z0],
            "ScanStage:axis_length": [x1, y1, 1.0],
            "ScanStage:axis_step_size": [dx, dy, 1.0],
            "ScanStage:axis_step_size_unit": "nm",
            "Rec:LapseTime": 2,
        }
    }

    return stack, attrs, nx_s, ny_s, nx_c, ny_c


def _write_monalisa_zarr(path, stack: np.ndarray, attrs: dict, detector_name: str = "CAM"):
    root = zarr.group(store=ZarrStorer._make_store(str(path)), overwrite=True)
    det_group = root.create_group(detector_name)
    array = ZarrStorer._create_array(
        det_group,
        "data",
        data=stack,
        chunks=(25, *stack.shape[-2:]),
    )
    array.attrs["detector_name"] = detector_name
    array.attrs["writing"] = False
    array.attrs["axes"] = ["T", "Y", "X"]
    array.attrs["recording:detector_name"] = detector_name
    array.attrs["recording:dataset_path"] = f"/{detector_name}/data"
    array.attrs["recording:source_format"] = "ZARR"
    array.attrs["recording:expected_frames"] = int(stack.shape[0])
    array.attrs["recording:frames_per_stack"] = int(stack.shape[0])

    metadata = det_group.create_group("metadata")
    imswitch_data = attrs["ImswitchData"]
    scan_stage = metadata.create_group("ScanStage")
    scan_stage.attrs["axis_startpos"] = imswitch_data["ScanStage:axis_startpos"]
    scan_stage.attrs["axis_length"] = imswitch_data["ScanStage:axis_length"]
    scan_stage.attrs["axis_step_size"] = imswitch_data["ScanStage:axis_step_size"]
    if "ScanStage:axis_step_size_unit" in imswitch_data:
        scan_stage.attrs["axis_step_size_unit"] = imswitch_data[
            "ScanStage:axis_step_size_unit"
        ]
    rec = metadata.create_group("Rec")
    rec.attrs["LapseTime"] = imswitch_data["Rec:LapseTime"]
    return root


def test_monalisa_reconstructor_supports_streaming():
    """Test that MonalisaReconstructor declares streaming support."""
    reconstructor = MonalisaReconstructor()
    assert hasattr(reconstructor, "supports_streaming")
    assert reconstructor.supports_streaming is True
    assert hasattr(reconstructor, "make_session")


def test_make_session_returns_streaming_session():
    """Unified Fast jobs now use a distinct, algorithm-equivalent session."""
    reconstructor = MonalisaReconstructor()
    session = reconstructor.make_session()
    assert isinstance(session, StreamingSession)
    from imswitch.improcess.reconstructors.monalisa.unified_fast_session import (
        UnifiedFastStreamingSession,
    )
    assert isinstance(session, UnifiedFastStreamingSession)


def test_live_session_deinterleaves_per_line_conditions():
    """Fast Gauss scatters [line/A, line/B] blocks into separate outputs."""

    class _IdentityProcessor:
        frame_inds = np.arange(6, dtype=np.int64).reshape(6, 1)

        @staticmethod
        def process_chunk(chunk):
            return np.asarray(chunk)

    session = MonalisaLiveSession()
    session.processor = _IdentityProcessor()
    session.nx_s = 3
    session.ny_s = 2
    session.num_linesteps = 2
    session.num_frames_per_condition = 6
    session.num_frames_in_stack = 12
    session.reconstructed = np.zeros((1, 1, 2, 1, 2, 3), dtype=np.float32)
    frames = np.arange(12, dtype=np.float32).reshape(12, 1, 1)

    session.push(frames, 0, 12)

    np.testing.assert_array_equal(
        session.reconstructed[0, 0, 0, 0],
        np.array([[0, 1, 2], [6, 7, 8]], dtype=np.float32),
    )
    np.testing.assert_array_equal(
        session.reconstructed[0, 0, 1, 0],
        np.array([[3, 4, 5], [9, 10, 11]], dtype=np.float32),
    )


def test_fast_gauss_geometry_treats_linesteps_as_one_interleaved_stack():
    reconstructor = MonalisaReconstructor()
    attrs = {
        'ScanStage:axis_startpos': [0.0, 0.0, 0.0],
        'ScanStage:axis_length': [0.9, 0.9, 1.0],
        'ScanStage:axis_step_size': [0.05, 0.05, 1.0],
        'ScanTTL:Nx': 18,
        'ScanTTL:Ny': 18,
        'ScanTTL:n_linesteps': 2,
        'recording:frames_per_stack': 648,
    }

    geometry = reconstructor._fast_gauss_geometry_from_attrs(attrs, 648)

    assert geometry is not None
    assert geometry['frames_per_stack'] == 648
    assert geometry['num_timepoints'] == 1
    assert geometry['n_linesteps'] == 2
    assert geometry['scan_params']['steps'] == [18, 18, 1, 2]
    assert geometry['scan_params']['n_linesteps'] == 2


def test_live_session_begin(synthetic_stack):
    """Test StreamingSession.begin with synthetic data."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
    )

    reconstructor = MonalisaReconstructor()
    session = MonalisaLiveSession()

    plan = session.begin(init_obj, params={"use_gpu": False})

    assert plan.out_shape[0] == 1
    assert plan.out_shape[1] == 1
    assert plan.out_shape[2] == 2
    assert plan.out_shape[3] == 1
    assert plan.out_shape[4] > 0
    assert plan.out_shape[5] > 0
    assert plan.dtype == np.dtype(np.float32)
    assert "Dataset" in plan.axis_labels
    assert "Base" in plan.axis_labels
    assert "T" in plan.axis_labels
    assert session.pattern_source == "auto"
    assert set(session.pattern_params) == {"row_offset", "col_offset", "row_period", "col_period"}


def _recorded_stack_info(frame_shape, layout, num_frames):
    """StackInfo carrying a producer-authored layout, as the live sources do."""
    from imswitch.improcess.model.acquisition_layout_resolver import (
        ResolvedAcquisitionLayout,
    )

    return StackInfo(
        frame_shape=frame_shape,
        dtype=np.dtype(np.uint16),
        expected_frames=num_frames,
        acquisition_layout=ResolvedAcquisitionLayout(
            layout=layout, source="explicit", confidence="certain"
        ),
    )


def test_live_session_prefers_the_recorded_layout_over_stage_extents(synthetic_stack):
    """Live and offline resolve one recording through the same contract.

    The stage attrs here imply a 10x10 grid; the recording says 5x20. The
    recording wins, so a live reconstruction cannot disagree with the batch
    reconstruction of the same file.
    """
    from imswitch.imcommon.model.acquisition_layout import (
        ACQUISITION_LAYOUT_SCHEMA,
        PAYLOAD_DETECTOR_FRAME_STREAM,
        AcquisitionLayout,
        AcquisitionLoop,
    )

    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    layout = AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA,
        payload_kind=PAYLOAD_DETECTOR_FRAME_STREAM,
        detector="detector_0",
        storage_axes=("frame", "detector_y", "detector_x"),
        event_loops=(
            AcquisitionLoop("scan_y", "scan_y", 20, step=0.05, unit="um"),
            AcquisitionLoop("scan_x", "scan_x", 5, step=0.05, unit="um"),
        ),
        scan_source="ScanControllerAdvanced",
    )
    init_obj = StreamInit(
        name="recorded",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
        stack_info=_recorded_stack_info(stack.shape[-2:], layout, stack.shape[0]),
    )

    session = MonalisaLiveSession()
    plan = session.begin(init_obj, params={"use_gpu": False})

    assert (session.nx_s, session.ny_s) == (5, 20)
    # The recorded layout describes this partition only. Its local n_time=1
    # must not collapse the enclosing lapse from the recorder metadata.
    assert plan.out_shape[2] == 2


def test_live_session_refuses_conditions_laid_out_per_image(synthetic_stack):
    """The streaming path de-interleaves conditions per line, nothing else.

    Conditions interleaved per line -- the Advanced producer's order -- are
    part of the stack the session consumes (see
    ``test_monalisa_linestep_layout_seam``). A recording that declares one
    complete image per condition is a different frame order, and is refused
    rather than quietly reshaped.
    """
    from imswitch.imcommon.model.acquisition_layout import (
        ACQUISITION_LAYOUT_SCHEMA,
        PAYLOAD_DETECTOR_FRAME_STREAM,
        AcquisitionLayout,
        AcquisitionLoop,
    )

    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    layout = AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA,
        payload_kind=PAYLOAD_DETECTOR_FRAME_STREAM,
        detector="detector_0",
        storage_axes=("frame", "detector_y", "detector_x"),
        event_loops=(
            AcquisitionLoop("linestep", "condition", 2, labels=("A", "B")),
            AcquisitionLoop("scan_y", "scan_y", 5, step=0.05, unit="um"),
            AcquisitionLoop("scan_x", "scan_x", 10, step=0.05, unit="um"),
        ),
        scan_source="ScanControllerAdvanced",
    )
    init_obj = StreamInit(
        name="per-image-conditions",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
        stack_info=_recorded_stack_info(stack.shape[-2:], layout, stack.shape[0]),
    )

    session = MonalisaLiveSession()
    with pytest.raises(ValueError, match="not interleaved per line"):
        session.begin(init_obj, params={"use_gpu": False})


def test_live_session_treats_null_lapse_metadata_as_missing(synthetic_stack):
    """Legacy `"null"` timepoint metadata must not reach the output shape."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    attrs = {"ImswitchData": dict(attrs["ImswitchData"])}
    attrs["ImswitchData"]["Rec:LapseTime"] = "null"
    attrs["ImswitchData"]["recording:num_timepoints"] = "null"

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
    )

    session = MonalisaLiveSession()
    plan = session.begin(init_obj, params={"use_gpu": False})

    assert plan.out_shape[2] == 1


def test_live_session_uses_expected_frames_when_timepoints_are_missing(synthetic_stack):
    """Expected frame count is a useful fallback when explicit timepoints are absent."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    attrs = {"ImswitchData": dict(attrs["ImswitchData"])}
    attrs["ImswitchData"]["Rec:LapseTime"] = "null"
    stack_info = StackInfo(
        frame_shape=stack.shape[-2:],
        dtype=stack.dtype,
        attrs=attrs,
        expected_frames=stack.shape[0] * 3,
    )

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
        stack_info=stack_info,
    )

    session = MonalisaLiveSession()
    plan = session.begin(init_obj, params={"use_gpu": False})

    assert plan.out_shape[2] == 3


def test_live_session_prefers_stack_info_logical_time_extent(synthetic_stack):
    """The source's logical stream contract outranks partition-local metadata."""
    stack, attrs, *_ = synthetic_stack
    attrs = {"ImswitchData": dict(attrs["ImswitchData"])}
    attrs["ImswitchData"]["Rec:LapseTime"] = 1
    stack_info = StackInfo(
        frame_shape=stack.shape[-2:],
        dtype=stack.dtype,
        attrs=attrs,
        frames_per_stack=stack.shape[0],
        planned_timepoints=4,
    )
    init_obj = StreamInit(
        name="planned-lapse",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
        stack_info=stack_info,
    )

    session = MonalisaLiveSession()
    plan = session.begin(init_obj, params={"use_gpu": False})

    assert plan.out_shape[2] == 4


def test_live_session_grows_short_timepoint_plan_without_dropping_data(synthetic_stack):
    """A bad/unknown plan may cost one resize, but never a lost timepoint."""
    stack, attrs, nx_s, ny_s, *_ = synthetic_stack
    attrs = {"ImswitchData": dict(attrs["ImswitchData"])}
    attrs["ImswitchData"]["Rec:LapseTime"] = 1
    fps = nx_s * ny_s
    stack_info = StackInfo(
        frame_shape=stack.shape[-2:],
        dtype=stack.dtype,
        attrs=attrs,
        frames_per_stack=fps,
        planned_timepoints=1,
    )
    init_obj = StreamInit(
        name="growing-lapse",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
        stack_info=stack_info,
    )

    session = MonalisaLiveSession()
    plan = session.begin(init_obj, params={"use_gpu": False})
    assert plan.out_shape[2] == 1

    session.push(stack, fps, 2 * fps)

    assert session.reconstructed.shape[2] >= 2
    assert session.live_plane() is None  # shape change requests a full refresh
    result = session.result()
    assert result.data.shape[2] == 2
    assert not np.all(result.data[0, 0, 1, 0] == 0)
    plane = session.live_plane()
    assert plane is not None and plane[0] == 1

    # Growing geometrically may reserve more internal capacity than is logically
    # present. The published Result must expose only observed timepoints.
    session.push(stack, 2 * fps, 3 * fps)
    assert session.reconstructed.shape[2] >= 3
    assert session.live_plane() is None
    result = session.result()
    assert result.data.shape[2] == 3
    assert not np.all(result.data[0, 0, 2, 0] == 0)


def test_live_session_converts_scan_stage_micrometer_steps_to_result_scale(synthetic_stack):
    """ImControl ScanStage step sizes are micrometers, but results expose nm."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    attrs = {"ImswitchData": dict(attrs["ImswitchData"])}
    attrs["ImswitchData"].pop("ScanStage:axis_step_size_unit", None)
    attrs["ImswitchData"]["ScanStage:axis_length"] = [0.45, 0.45, 1.0]
    attrs["ImswitchData"]["ScanStage:axis_step_size"] = [0.05, 0.05, 1.0]

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
    )

    session = MonalisaLiveSession()
    plan = session.begin(init_obj, params={"use_gpu": False})
    result = session.result()

    # Reconstructed pitch == scan step size (50 nm here), not step/focus-count.
    expected_px = (50.0, 50.0)
    assert plan.axis_scales[-2:] == pytest.approx(expected_px)
    assert result.output_pixel_size_nm == pytest.approx(expected_px)
    assert result.axis_scales[-2:] == pytest.approx(expected_px)
    assert result.scan_params["step_sizes"][:2] == pytest.approx([50.0, 50.0])


def test_live_session_prefers_scan_ttl_grid_counts(synthetic_stack):
    """Older scan files can report the real grid only via ScanTTL:Nx/Ny."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    attrs = {"ImswitchData": dict(attrs["ImswitchData"])}
    attrs["ImswitchData"]["ScanStage:axis_length"] = [550.0, 550.0, 1.0]
    attrs["ImswitchData"]["ScanTTL:Nx"] = nx_s
    attrs["ImswitchData"]["ScanTTL:Ny"] = ny_s

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
    )

    session = MonalisaLiveSession()
    session.begin(init_obj, params={"use_gpu": False})

    assert session.nx_s == nx_s
    assert session.ny_s == ny_s
    assert session.num_frames_in_stack == stack.shape[0]


def test_live_session_accepts_scan_size_geometry_with_stack_frame_count(synthetic_stack):
    """Live ImControl metadata uses axis_length as size, not endpoint."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    attrs = {"ImswitchData": dict(attrs["ImswitchData"])}
    attrs["ImswitchData"]["ScanStage:axis_length"] = [500.0, 500.0, 1.0]
    stack_info = StackInfo(
        frame_shape=stack.shape[-2:],
        dtype=stack.dtype,
        attrs=attrs,
        frames_per_stack=stack.shape[0],
    )

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
        stack_info=stack_info,
    )

    session = MonalisaLiveSession()
    session.begin(init_obj, params={"use_gpu": False})

    assert session.nx_s == nx_s
    assert session.ny_s == ny_s
    assert session.num_frames_in_stack == stack.shape[0]


def test_live_session_from_zarr_live_source(tmp_path, synthetic_stack):
    """Drive a real MoNaLISA live session from a structured ZarrLiveSource."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    zarr_path = tmp_path / "monalisa-live.zarr"
    _write_monalisa_zarr(zarr_path, stack, attrs, detector_name="CAM")

    source = ZarrLiveSource(detector_name="CAM", chunk_size=25)
    stack_info = source.open(zarr_path)

    chunks = []
    total_frames = 0
    while total_frames < stack_info.frames_per_stack:
        new_chunks = source.poll()
        assert new_chunks
        chunks.extend(new_chunks)
        total_frames += sum(chunk.data.shape[0] for chunk in new_chunks)

    init_data = np.concatenate([chunk.data for chunk in chunks], axis=0)
    assert init_data.shape == stack.shape
    assert stack_info.attrs["ScanStage:axis_startpos"] == attrs["ImswitchData"]["ScanStage:axis_startpos"]
    assert stack_info.attrs["Rec:LapseTime"] == attrs["ImswitchData"]["Rec:LapseTime"]

    init_obj = StreamInit(
        name="monalisa-live",
        dataset_name=stack_info.detector_name,
        data=init_data,
        attrs=stack_info.attrs,
        stack_info=stack_info,
    )

    reconstructor = MonalisaReconstructor()
    session = MonalisaLiveSession()
    plan = session.begin(init_obj, params={"use_gpu": False})
    result = session.result()

    assert result.data.shape == plan.out_shape
    assert result.data.dtype == np.dtype(np.float32)
    assert np.all(np.isfinite(result.data))
    assert not np.all(result.data == 0)
    source.close()
    session.close()


def test_live_session_push_and_result(synthetic_stack):
    """Test StreamingSession push and result with chunked data."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack

    first_chunk = stack[:50]
    second_chunk = stack[50:]

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
    )

    reconstructor = MonalisaReconstructor()
    session = MonalisaLiveSession()

    plan = session.begin(init_obj, params={"use_gpu": False})

    session.push(first_chunk, 0, 50)

    session.push(second_chunk, 50, 100)

    result = session.result()

    assert result is not None
    assert result.data.shape == plan.out_shape
    assert result.data.dtype == plan.dtype
    assert np.all(np.isfinite(result.data))
    assert not np.all(result.data == 0)


def test_live_session_multi_timepoint_global_indices(synthetic_stack):
    """A second timepoint pushed with GLOBAL frame indices (as the single-file
    lapse source streams them) must scatter into time_index 1 using LOCAL
    frame_inds positions — not index the per-stack frame_inds out of range."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    fps = nx_s * ny_s  # frames per stack; fixture Rec:LapseTime == 2

    init_obj = StreamInit(
        name="lapse_stack", dataset_name="detector_0", data=stack, attrs=attrs,
    )
    session = MonalisaLiveSession()
    plan = session.begin(init_obj, params={"use_gpu": False})

    # begin() already scattered timepoint 0. Push the same stack as timepoint 1
    # using global indices [fps : 2*fps] — this is what ZarrLapseSource emits.
    assert plan.out_shape[2] == 2  # two timepoints allocated
    session.push(stack, fps, 2 * fps)

    result = session.result()
    tp0 = result.data[0, 0, 0, 0]
    tp1 = result.data[0, 0, 1, 0]
    # Both timepoints filled, and identical input -> identical reconstruction.
    assert not np.all(tp1 == 0)
    np.testing.assert_array_equal(tp0, tp1)


def test_live_session_begin_splits_oversized_initial_chunk(synthetic_stack):
    """If startup hands two stacks at once, scatter them as two timepoints."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    two_stacks = np.concatenate([stack, stack], axis=0)
    attrs = {"ImswitchData": dict(attrs["ImswitchData"])}
    attrs["ImswitchData"]["Rec:LapseTime"] = 2
    stack_info = StackInfo(
        frame_shape=stack.shape[-2:],
        dtype=stack.dtype,
        attrs=attrs,
        frames_per_stack=stack.shape[0],
        expected_frames=two_stacks.shape[0],
    )

    init_obj = StreamInit(
        name="two-stack-init",
        dataset_name="detector_0",
        data=two_stacks,
        attrs=attrs,
        stack_info=stack_info,
    )

    session = MonalisaLiveSession()
    plan = session.begin(init_obj, params={"use_gpu": False})

    assert plan.out_shape[2] == 2
    result = session.result()
    tp0 = result.data[0, 0, 0, 0]
    tp1 = result.data[0, 0, 1, 0]
    assert not np.all(tp0 == 0)
    assert not np.all(tp1 == 0)
    np.testing.assert_array_equal(tp0, tp1)


def test_live_session_bleaching_correction_uses_first_frame_energy(synthetic_stack):
    """Fast-Gauss live reconstruction uses the same power-1 energy correction."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    chunk = stack[:3].astype(np.float32)
    chunk *= np.array([1.0, 0.8, 0.6], dtype=np.float32)[:, np.newaxis, np.newaxis]

    session = MonalisaLiveSession()
    corrected = session._apply_bleaching_correction(chunk)

    energies = np.sum(chunk, axis=(1, 2), dtype=np.float64)
    expected_scale = (energies[0] / energies).astype(np.float32)
    expected = chunk * expected_scale[:, np.newaxis, np.newaxis]

    assert session._bleach_reference_energy == pytest.approx(float(energies[0]))
    np.testing.assert_allclose(corrected, expected, rtol=1e-6, atol=1e-4)


def test_live_session_begin_honors_bleaching_correction_param(synthetic_stack):
    """The live fast-Gauss path honors the MoNaLISA parameter widget checkbox."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
    )

    session = MonalisaLiveSession()
    session.begin(init_obj, params={"use_gpu": False, "bleaching_correction": True})

    expected_reference = np.sum(stack[0].astype(np.float32), dtype=np.float64)
    assert session.bleaching_correction is True
    assert session._bleach_reference_energy == pytest.approx(float(expected_reference))



def test_monalisa_process_can_run_fast_gauss_offline(synthetic_stack):
    """Offline MoNaLISA process() can use the live fast-Gauss algorithm."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    data_obj = InMemoryStackWrapper(
        name="offline-fast-gauss",
        dataset_name="detector_0",
        data=stack,
        attrs={},
    )
    params = {
        "reconstruction_method": "Fast Gauss MoNaLISA",
        "device": "CPU",
        "bleaching_correction": False,
        "row_offset": 3.0,
        "col_offset": 4.0,
        "row_period": 20.0,
        "col_period": 25.0,
        "scan_params": {
            "dimensions": ["Right-Left", "Up-Down", "Back-Front", "Timepoints"],
            "directions": ["pos", "pos", "pos"],
            "steps": [str(nx_s), str(ny_s), "1", "1"],
            "step_sizes": ["50", "50", "1", "1"],
            "unidirectional": False,
        },
    }

    result = MonalisaReconstructor().process(data_obj, params)

    assert result.name == "offline-fast-gauss"
    assert result.data.ndim == 6
    assert result.data.shape[:4] == (1, 1, 1, 1)
    assert result.data.shape[-2:] == (
        int(np.ceil((stack.shape[-2] - 3.0) / 20.0)) * ny_s,
        int(np.ceil((stack.shape[-1] - 4.0) / 25.0)) * nx_s,
    )
    assert result.output_pixel_size_nm is not None
    assert result.coeffs is None
    assert np.all(np.isfinite(result.data))
    assert not np.all(result.data == 0)


def test_fast_gauss_places_conditions_laid_out_per_image():
    """The live session de-interleaves conditions per line, nothing else.

    An 18x18x2 scan whose conditions are interleaved per line is one 648-frame
    stack the session handles (``test_monalisa_linestep_layout_seam``);
    reading it as two 324-frame time blocks was the bug this contract exists
    to prevent. A recording that declares one complete image per condition is
    a different order the session cannot reassemble; it used to be refused,
    and is now placed frame by frame, one output plane per condition.
    """
    from imswitch.imcommon.model.acquisition_layout import (
        ACQUISITION_LAYOUT_SCHEMA,
        PAYLOAD_DETECTOR_FRAME_STREAM,
        AcquisitionLayout,
        AcquisitionLoop,
        encode_acquisition_layout,
    )

    rows = cols = 18
    layout = AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA,
        payload_kind=PAYLOAD_DETECTOR_FRAME_STREAM,
        detector="detector_0",
        storage_axes=("frame", "detector_y", "detector_x"),
        event_loops=(
            AcquisitionLoop("linestep", "condition", 2, labels=("A", "B")),
            AcquisitionLoop("scan_y", "scan_y", rows, step=0.05, unit="um"),
            AcquisitionLoop("scan_x", "scan_x", cols, step=0.05, unit="um"),
        ),
        scan_source="ScanControllerAdvanced",
    )
    data_obj = InMemoryStackWrapper(
        name="offline-fast-gauss-linesteps",
        dataset_name="detector_0",
        data=np.zeros((rows * cols * 2, 20, 20), dtype=np.uint16),
        attrs={
            "AcquisitionLayout:schema": ACQUISITION_LAYOUT_SCHEMA,
            "AcquisitionLayout:json": encode_acquisition_layout(layout),
            "ScanStage:axis_startpos": [0.0, 0.0, 0.0],
            "ScanStage:axis_length": [0.9, 0.9, 1.0],
            "ScanStage:axis_step_size": [0.05, 0.05, 1.0],
            "writing": False,
            "recording:completion_outcome": "complete",
        },
    )
    params = {
        "reconstruction_method": "Fast Gauss MoNaLISA",
        "device": "CPU",
        "bleaching_correction": False,
        # Frames of zeros have no pattern to find; the panel's pattern stands in.
        "row_offset": 2.0, "col_offset": 2.0, "row_period": 5.0, "col_period": 5.0,
        "pixel_size_nm": 50.0,
        "scan_params": {
            "dimensions": ["Right-Left", "Up-Down", "Back-Front", "Timepoints"],
            "directions": ["pos", "pos", "pos"],
            "steps": ["18", "18", "1", "2"],
            "step_sizes": ["50", "50", "1", "1"],
            "unidirectional": False,
        },
    }

    result = MonalisaReconstructor().process(data_obj, params)
    # One output plane per condition, on the T axis as the classic path has it.
    assert result.data.shape[:4] == (1, 1, 2, 1)
    assert result.placement is not None and result.placement.n_conditions == 2
    assert result.acquisition_projection["display_name"] == "Condition"


def test_fast_gauss_offline_uses_file_scan_metadata_when_params_mismatch(synthetic_stack):
    """Old files can carry the correct grid in ScanTTL even when the UI params differ."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    two_stacks = np.concatenate([stack, stack], axis=0)
    imswitch_data = attrs["ImswitchData"]
    data_attrs = {
        "ScanStage:axis_startpos": imswitch_data["ScanStage:axis_startpos"],
        # Would imply 12x12 via endpoint-style inference; ScanTTL is correct.
        "ScanStage:axis_length": [0.55, 0.55, 1.0],
        "ScanStage:axis_step_size": [0.05, 0.05, 1.0],
        "ScanTTL:Nx": nx_s,
        "ScanTTL:Ny": ny_s,
    }
    data_obj = InMemoryStackWrapper(
        name="offline-fast-gauss-file-metadata",
        dataset_name="detector_0",
        data=two_stacks,
        attrs=data_attrs,
    )
    params = {
        "reconstruction_method": "Fast Gauss MoNaLISA",
        "device": "CPU",
        "bleaching_correction": False,
        "scan_params": {
            "dimensions": ["Right-Left", "Up-Down", "Back-Front", "Timepoints"],
            "directions": ["pos", "pos", "pos"],
            "steps": ["25", "25", "1", "1"],
            "step_sizes": ["50", "50", "1", "1"],
            "unidirectional": False,
        },
    }

    result = MonalisaReconstructor().process(data_obj, params)

    assert result.data.shape[2] == 2
    assert result.scan_params["steps"] == [nx_s, ny_s, 1, 2]
    assert result.scan_params["step_sizes"][:2] == pytest.approx([50.0, 50.0])
    # Reconstructed pitch == scan step size (50 nm), not step/focus-count.
    assert result.output_pixel_size_nm == pytest.approx((50.0, 50.0))
    assert np.all(np.isfinite(result.data))
    assert not np.all(result.data == 0)


def test_fast_gauss_offline_reconstructs_line_interleaved_conditions(synthetic_stack):
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    interleaved = np.empty((stack.shape[0] * 2, *stack.shape[1:]), dtype=np.float32)
    for row in range(ny_s):
        source = stack[row * nx_s:(row + 1) * nx_s]
        target = row * nx_s * 2
        interleaved[target:target + nx_s] = source
        interleaved[target + nx_s:target + 2 * nx_s] = source * 2

    imswitch_data = attrs['ImswitchData']
    data_obj = InMemoryStackWrapper(
        name='offline-fast-gauss-linesteps',
        dataset_name='detector_0',
        data=interleaved,
        attrs={
            'ScanStage:axis_startpos': imswitch_data['ScanStage:axis_startpos'],
            'ScanStage:axis_length': imswitch_data['ScanStage:axis_length'],
            'ScanStage:axis_step_size': imswitch_data['ScanStage:axis_step_size'],
            'ScanStage:axis_step_size_unit': 'nm',
            'ScanTTL:Nx': nx_s,
            'ScanTTL:Ny': ny_s,
            'ScanTTL:n_linesteps': 2,
            'recording:frames_per_stack': interleaved.shape[0],
            'recording:num_timepoints': 1,
        },
    )
    params = {
        'reconstruction_method': 'Fast Gauss MoNaLISA',
        'device': 'CPU',
        'bleaching_correction': False,
        'row_offset': 5.0,
        'col_offset': 5.0,
        'row_period': 10.0,
        'col_period': 10.0,
        'scan_params': {
            'dimensions': ['Right-Left', 'Up-Down', 'Back-Front', 'Timepoints'],
            'directions': ['pos', 'pos', 'pos'],
            'steps': [str(nx_s), str(ny_s), '1', '1'],
            'step_sizes': ['50', '50', '1', '1'],
            'unidirectional': False,
        },
    }

    result = MonalisaReconstructor().process(data_obj, params)

    assert result.data.shape[:4] == (1, 1, 2, 1)
    assert result.scan_params['n_linesteps'] == 2
    np.testing.assert_allclose(
        result.data[0, 0, 1, 0],
        result.data[0, 0, 0, 0] * 2,
        rtol=1e-5,
        atol=1e-5,
    )


def test_fast_gauss_offline_accepts_legacy_scan_dimension_labels(synthetic_stack):
    """The visible legacy MoNaLISA scan dialog uses slash-style dimension labels."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    data_obj = InMemoryStackWrapper(
        name="offline-fast-gauss-legacy-labels",
        dataset_name="detector_0",
        data=stack,
        attrs={},
    )
    params = {
        "reconstruction_method": "Fast Gauss MoNaLISA",
        "device": "CPU",
        "bleaching_correction": False,
        "scan_params": {
            "dimensions": ["Up/Down", "Right/Left", "Back/Forth", "Timepoints"],
            "directions": ["pos", "pos", "pos"],
            "steps": [str(ny_s), str(nx_s), "1", "1"],
            "step_sizes": ["50", "50", "1", "1"],
            "unidirectional": False,
        },
    }

    result = MonalisaReconstructor().process(data_obj, params)

    assert result.data.shape[:4] == (1, 1, 1, 1)
    assert result.scan_params["dimensions"] == [
        "Up-Down", "Right-Left", "Back-Front", "Timepoints",
    ]
    assert np.all(np.isfinite(result.data))






def test_fast_gauss_measures_the_spot_width_on_the_frames():
    """The width is read from the mean frame, not from the PSF parameter: a
    nominal 220 nm PSF on a rig whose foci are 1.6 px read every amplitude
    through a filter a third too narrow."""
    scan = make_scan(steps=(10, 10), sigma=2.0, background=20.0, offset=(4.0, 5.0))
    attrs = {
        "ScanStage:axis_startpos": [0.0, 0.0, 0.0],
        "ScanStage:axis_length": [0.45, 0.45, 1.0],
        "ScanStage:axis_step_size": [0.05, 0.05, 1.0],
        "ScanStage:axis_step_size_unit": "um",
    }
    init_obj = StreamInit(name="s", dataset_name="d", data=scan.frames, attrs=attrs)
    session = MonalisaLiveSession()
    session.begin(init_obj, params={
        "use_gpu": False,
        "psf_fwhm_nm": 220.0, "pixel_size_nm": 77.0,       # would be 1.21 px
        "_monalisa_pattern_params": {
            "row_offset": 5.0, "col_offset": 4.0, "row_period": 11.0, "col_period": 11.0,
        },
    })
    assert session.processor.gaussian_sigma_px == pytest.approx(2.0, abs=0.1)
    # Without frames the PSF parameter stands in.
    assert session._resolve_gaussian_sigma_px(
        {"psf_fwhm_nm": 300.0, "pixel_size_nm": 100.0}
    ) == pytest.approx(300.0 / (2.355 * 100.0))


def test_fast_gauss_no_background_uses_matched_filter(synthetic_stack):
    """'No background' drops the constant-background term (pure matched filter)."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    init_obj = StreamInit(name="s", dataset_name="d", data=stack, attrs=attrs)

    session = MonalisaLiveSession()
    session.begin(init_obj, params={"use_gpu": False, "bg_modelling": "No background"})

    assert session.processor.fit_background is False




def test_fast_gauss_extractor_is_the_joint_fit():
    """The extractor recovers the amplitudes of overlapping Gaussian spots:
    with the old isolated fit a neighbour's light was read as one's own."""
    scan = make_scan(steps=(4, 4), sigma=2.0, background=20.0, offset=(4.0, 5.0))
    rows, cols = scan.frames.shape[1:]
    nx_c = int(np.ceil((cols - 4.0) / 11.0))
    ny_c = int(np.ceil((rows - 5.0) / 11.0))
    extractor = make_fast_gauss_extractor(
        11.0, 4.0, 11.0, 5.0, nx_c, ny_c, 4, 4, rows, cols, gaussian_sigma_px=2.0
    )
    assert isinstance(extractor, FastGaussExtractor)
    assert extractor.operator.joint and extractor.operator.background == "constant"
    amplitudes = extractor.process_chunk(scan.frames)
    assert amplitudes.shape == (scan.frames.shape[0], nx_c * ny_c)
    # The synthetic foci of make_scan include a margin outside the frame; the
    # extractor's grid is the in-frame ones, in row-major order.
    inside = (
        (scan.focus_x >= 0) & (scan.focus_x < cols)
        & (scan.focus_y >= 0) & (scan.focus_y < rows)
    )
    order = np.lexsort((scan.focus_x[inside], scan.focus_y[inside]))
    truth = scan.amplitude[:, inside][:, order]
    interior = (scan.focus_x[inside][order] > 8) & (scan.focus_x[inside][order] < cols - 8) \
        & (scan.focus_y[inside][order] > 8) & (scan.focus_y[inside][order] < rows - 8)
    np.testing.assert_allclose(amplitudes[:, interior], truth[:, interior], rtol=2e-3, atol=0.2)
    # One frame at a time gives the same answer.
    np.testing.assert_allclose(extractor.process_frame(scan.frames[3]), amplitudes[3], rtol=1e-5)


def test_fast_gauss_extractor_rejects_a_zero_sigma():
    with pytest.raises(ValueError, match="gaussian_sigma_px"):
        FastGaussExtractor(10.0, 5.0, 10.0, 5.0, 10, 10, 10, 10, 100, 100, gaussian_sigma_px=0.0)


def test_the_device_solve_mirrors_the_cpu_solve(monkeypatch):
    """The GPU path is the CPU solve with CuPy in place of NumPy and SciPy.

    Without a device it is run here with NumPy and SciPy standing in for
    them, so that what the GPU would compute is checked against the
    operator's own answer.
    """
    import types

    import scipy.sparse
    import scipy.sparse.linalg

    from imswitch.improcess.reconstructors.monalisa import extraction as extraction_backend

    fake_cp = types.SimpleNamespace(
        asarray=np.asarray, asnumpy=np.asarray, where=np.where, maximum=np.maximum,
        sqrt=np.sqrt, sum=np.sum,
        float32=np.float32, float64=np.float64, ndarray=np.ndarray,
    )
    monkeypatch.setattr(extraction_backend, "CUPY_AVAILABLE", True)
    monkeypatch.setattr(extraction_backend, "cp", fake_cp)
    monkeypatch.setattr(extraction_backend, "cusparse", scipy.sparse)
    monkeypatch.setattr(extraction_backend, "cusparse_linalg", scipy.sparse.linalg)

    scan = make_scan(steps=(3, 3), sigma=2.0, background=20.0, offset=(4.0, 5.0))
    rows, cols = scan.frames.shape[1:]
    nx_c = int(np.ceil((cols - 4.0) / 11.0))
    ny_c = int(np.ceil((rows - 5.0) / 11.0))
    args = (11.0, 4.0, 11.0, 5.0, nx_c, ny_c, 3, 3, rows, cols)
    device = make_fast_gauss_extractor(*args, gaussian_sigma_px=2.0, use_gpu=True)
    host = make_fast_gauss_extractor(*args, gaussian_sigma_px=2.0, use_gpu=False)
    assert device.use_gpu is True and host.use_gpu is False
    on_device = device.process_chunk_gpu(scan.frames)
    np.testing.assert_allclose(on_device, host.process_chunk(scan.frames), rtol=1e-5, atol=1e-4)
    np.testing.assert_allclose(device.process_chunk(scan.frames), on_device)


@pytest.mark.skipif(CUPY_AVAILABLE, reason="CuPy is installed: the device path is taken")
def test_a_gpu_request_without_cupy_runs_on_the_cpu():
    extractor = make_fast_gauss_extractor(
        10.0, 5.0, 10.0, 5.0, 10, 10, 10, 10, 100, 100, use_gpu=True
    )
    assert extractor.use_gpu is False
    with pytest.raises(RuntimeError, match="GPU"):
        extractor.process_chunk_gpu(np.zeros((1, 100, 100)))

def test_live_session_finish(synthetic_stack):
    """Test StreamingSession finish returns final result."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
    )

    reconstructor = MonalisaReconstructor()
    session = MonalisaLiveSession()

    plan = session.begin(init_obj, params={"use_gpu": False})

    session.push(stack, 0, 100)

    final_result = session.finish()

    assert final_result is not None
    assert final_result.data.shape == plan.out_shape
    assert np.all(np.isfinite(final_result.data))


def test_live_session_close(synthetic_stack):
    """Test StreamingSession close cleans up resources."""
    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
    )

    reconstructor = MonalisaReconstructor()
    session = MonalisaLiveSession()

    session.begin(init_obj, params={"use_gpu": False})

    session.close()



def _require_gpu():
    """Skip unless cupy is importable AND a CUDA device is actually usable."""
    cp = pytest.importorskip("cupy")
    try:
        float(cp.zeros(1).sum())
    except Exception as exc:  # cupy installed but no working device
        pytest.skip(f"no usable CUDA device: {exc}")
    return cp


def test_live_session_gpu_matches_cpu(synthetic_stack):
    """The GPU hot-plane path reconstructs the same volume as the CPU path."""
    _require_gpu()
    stack, attrs, *_ = synthetic_stack
    init_obj = StreamInit(
        name="s", dataset_name="d", data=stack, attrs=attrs
    )

    cpu = MonalisaLiveSession()
    cpu.begin(init_obj, params={"use_gpu": False})
    cpu.push(stack[50:], 50, 100)
    cpu_data = cpu.result().data
    cpu.close()

    gpu = MonalisaLiveSession()
    gpu.begin(init_obj, params={"use_gpu": True})
    gpu.push(stack[50:], 50, 100)
    gpu_data = gpu.result().data
    gpu.close()

    assert gpu_data.shape == cpu_data.shape
    np.testing.assert_allclose(
        gpu_data, cpu_data, rtol=1e-3, atol=1e-3 * float(cpu_data.max())
    )


def test_live_session_gpu_defers_d2h_until_result(synthetic_stack):
    """Per-frame pushes accumulate on the device; result() performs the D2H."""
    _require_gpu()
    stack, attrs, *_ = synthetic_stack
    init_obj = StreamInit(
        name="s", dataset_name="d", data=stack, attrs=attrs
    )

    session = MonalisaLiveSession()
    session.begin(init_obj, params={"use_gpu": True})  # pushes timepoint 0

    # begin() scattered the init stack into the device plane but did not copy
    # it back yet -- the flush is lazy.
    assert session._hot_plane_dirty is True

    session.result()
    assert session._hot_plane_dirty is False

    # A further push re-dirties the plane; the next result() re-syncs it.
    session.push(stack[50:], 50, 100)
    assert session._hot_plane_dirty is True
    session.result()
    assert session._hot_plane_dirty is False
    session.close()



def test_live_plane_is_a_copy_not_a_view(synthetic_stack):
    stack, attrs, *_ = synthetic_stack
    session = MonalisaLiveSession()
    session.begin(StreamInit(name="s", dataset_name="d", data=stack, attrs=attrs),
                  params={"use_gpu": False})

    index, plane = session.live_plane()

    assert not np.shares_memory(plane, session.reconstructed)
    assert plane.ndim == session.reconstructed.ndim   # keeps all axes
    assert plane.shape[2] == 1                        # T axis length 1
    assert 0 <= index < session.reconstructed.shape[2]


def test_live_plane_before_begin_returns_none():
    """Nothing to hand over until the output buffer exists."""
    assert MonalisaLiveSession().live_plane() is None


def test_planes_assemble_into_the_same_volume_as_result(synthetic_stack):
    """Writing each plane into a viewer-side buffer reproduces result() exactly."""
    stack, attrs, *_ = synthetic_stack
    session = MonalisaLiveSession()
    session.begin(StreamInit(name="s", dataset_name="d", data=stack, attrs=attrs),
                  params={"use_gpu": False})

    # The viewer's buffer is the first whole result -- a copy it then owns.
    gui_buffer = session.result().data
    assert not np.shares_memory(gui_buffer, session.reconstructed)

    n_frames = stack.shape[0]
    for i in range(n_frames, n_frames * 2):
        session.push(stack[i % n_frames][None], i, i + 1)
        if (i + 1) % 10 == 0:                     # as the viewer throttle would
            index, plane = session.live_plane()
            gui_buffer[:, :, index:index + 1] = plane

    np.testing.assert_array_equal(gui_buffer, session.result().data)
    session.close()


# --- saving ----------------------------------------------------------------


def test_saved_tiff_is_a_conformant_imagej_hyperstack(synthetic_stack, tmp_path):
    """`bigtiff` and `imagej` together make tifffile warn and produce a file
    ImageJ may refuse. Only one of them may be set."""
    import warnings

    import tifffile

    stack, attrs, *_ = synthetic_stack
    session = MonalisaLiveSession()
    session.begin(StreamInit(name="s", dataset_name="d", data=stack, attrs=attrs),
                  params={"use_gpu": False})

    out = tmp_path / "s_recon.tif"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        # "tiff" is OME-TIFF through the shared writer; the ImageJ
        # hyperstack is its own format.
        session.result().save(out, "imagej")

    nonconformant = [w for w in caught if "nonconformant" in str(w.message)]
    assert nonconformant == [], [str(w.message) for w in nonconformant]

    with tifffile.TiffFile(str(out)) as tf:
        assert tf.is_bigtiff is False
        assert tf.imagej_metadata["hyperstack"] is True
    session.close()


def test_save_rejects_unsupported_formats(synthetic_stack, tmp_path):
    stack, attrs, *_ = synthetic_stack
    session = MonalisaLiveSession()
    session.begin(StreamInit(name="s", dataset_name="d", data=stack, attrs=attrs),
                  params={"use_gpu": False})

    # HDF5 and Zarr are image containers the shared writers take; a table
    # format is not.
    with pytest.raises(ValueError, match="tiff"):
        session.result().save(tmp_path / "s.csv", "csv")
    session.close()


def test_live_session_missing_scan_geometry():
    """Test that begin raises clear error when scan geometry is missing."""
    stack = np.random.randint(50, 150, size=(100, 100, 100), dtype=np.uint16)

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs={},
    )

    reconstructor = MonalisaReconstructor()
    session = MonalisaLiveSession()

    with pytest.raises(ValueError, match="Missing ScanStage"):
        session.begin(init_obj, params={})


def test_live_session_invalid_data_shape():
    """Test that begin raises error for non-3D data."""
    stack = np.random.randint(50, 150, size=(100, 100), dtype=np.uint16)

    init_obj = StreamInit(
        name="test_stack",
        dataset_name="detector_0",
        data=stack,
        attrs={
            "ImswitchData": {
                "ScanStage:axis_startpos": [0.0, 0.0, 0.0],
                "ScanStage:axis_length": [450.0, 450.0, 1.0],
                "ScanStage:axis_step_size": [50.0, 50.0, 1.0],
                "Rec:LapseTime": 1,
            }
        },
    )

    reconstructor = MonalisaReconstructor()
    session = MonalisaLiveSession()

    with pytest.raises(ValueError, match="Expected 3D data"):
        session.begin(init_obj, params={})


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


def test_live_session_orients_from_data_and_cross_checks_the_layout(synthetic_stack):
    """Direction is not applied on top of the detected orientation.

    The eight orientation candidates already include every mirror, so a
    negative stage direction is resolved empirically; applying the layout's
    sign as well would flip twice. The layout is a cross-check: a recording
    that *claims* a negative Y while the data is plainly +y gets a warning,
    the detected orientation is used, and the result says so.
    """
    from imswitch.imcommon.model.acquisition_layout import (
        ACQUISITION_LAYOUT_SCHEMA,
        PAYLOAD_DETECTOR_FRAME_STREAM,
        AcquisitionLayout,
        AcquisitionLoop,
        TraversalRule,
    )

    stack, attrs, nx_s, ny_s, nx_c, ny_c = synthetic_stack
    layout = AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA,
        payload_kind=PAYLOAD_DETECTOR_FRAME_STREAM,
        detector="detector_0",
        storage_axes=("frame", "detector_y", "detector_x"),
        event_loops=(
            AcquisitionLoop("scan_y", "scan_y", ny_s, step=0.05, unit="um", direction=-1),
            AcquisitionLoop("scan_x", "scan_x", nx_s, step=0.05, unit="um", direction=1),
        ),
        traversal=(TraversalRule("scan_y", "forward"), TraversalRule("scan_x", "forward")),
        scan_source="ScanControllerPointScan",
    )
    init_obj = StreamInit(
        name="negative-y",
        dataset_name="detector_0",
        data=stack,
        attrs=attrs,
        stack_info=_recorded_stack_info(stack.shape[-2:], layout, stack.shape[0]),
    )
    session = MonalisaLiveSession()
    warnings = []
    session._logger.warning = lambda message, *args, **kwargs: warnings.append(str(message))

    session.begin(init_obj, params={"use_gpu": False})

    assert session.detected_orientation is not None
    assert session.scan_params["unidirectional"] is True
    detected_y = session.scan_params["directions"][1]
    if detected_y == "+":
        assert any("disagrees with the recorded layout" in w for w in warnings), warnings
    else:
        assert not any("disagrees" in w for w in warnings)
    assert (session.nx_s, session.ny_s, session.num_linesteps) == (nx_s, ny_s, 1)


def test_every_live_session_localizes_the_pattern_afresh_on_its_own_stack(
    synthetic_stack, monkeypatch
):
    """A live run never reuses a pattern: not the parameter fields, not a previous run's.

    Each session detects the grid once, on its own whole first stack (the
    detector averages it), and the pattern values in ``params`` -- what a
    parameter widget holds, possibly from an earlier session -- play no part.
    """
    from imswitch.improcess.reconstructors.monalisa.live_session import MonalisaLiveSession

    stack, attrs, *_ = synthetic_stack
    calls = []
    real_detect_grid = MonalisaLiveSession._detect_grid

    def recording_detect_grid(data, params):
        calls.append(data)
        return real_detect_grid(data, params)

    monkeypatch.setattr(MonalisaLiveSession, "_detect_grid", staticmethod(recording_detect_grid))
    stale = {"row_offset": 1.0, "col_offset": 1.0, "row_period": 20.0, "col_period": 20.0}
    runs = []
    for name, data in (("run1", stack), ("run2", np.roll(stack, 3, axis=-1))):
        session = MonalisaReconstructor().make_legacy_live_session()
        session.begin(
            StreamInit(name=name, dataset_name="CAM", data=data, attrs=attrs),
            {"use_gpu": False, **stale},
        )
        runs.append((session, data))

    assert len(calls) == 2                       # one fresh localization per run
    for (session, data), seen in zip(runs, calls):
        np.testing.assert_array_equal(seen, data)  # the run's own whole first stack
        assert session.pattern_source == "auto"
        assert session.pattern_params != stale    # the parameter fields are not used
    assert runs[0][0].pattern_params != runs[1][0].pattern_params


def test_an_explicit_pattern_is_the_offline_route_and_says_so(synthetic_stack):
    stack, attrs, *_ = synthetic_stack
    pattern = {"row_offset": 3.0, "col_offset": 4.0, "row_period": 20.0, "col_period": 25.0}
    session = MonalisaReconstructor().make_legacy_live_session()

    session.begin(
        StreamInit(name="offline", dataset_name="CAM", data=stack, attrs=attrs),
        {"use_gpu": False, "_monalisa_pattern_params": pattern},
    )

    assert session.pattern_source == "explicit"
    assert session.pattern_params == pattern


def test_unified_live_rejects_unimplemented_modern_estimator_and_full_options():
    from imswitch.improcess.reconstructors.monalisa.params import PRESET_FULL, apply_preset, default_params

    session = MonalisaLiveSession()
    fast = default_params()
    with pytest.raises(ValueError, match="offline-only"):
        session._validate_unified_live_params(fast)

    full = apply_preset(default_params(), PRESET_FULL)
    with pytest.raises(ValueError, match="Full mode is offline-only"):
        session._validate_unified_live_params(full)


def test_unified_fast_live_manual_spot_width_uses_new_fwhm_units():
    session = MonalisaLiveSession()
    sigma = session._resolve_gaussian_sigma_px({
        "spot_width_mode": "Manual/default",
        "spot_fwhm": 220.0,
        "spot_fwhm_unit": "nm",
        "pixel_size_nm": 77.0,
    })
    assert sigma == pytest.approx(220.0 / (2.3548200450309493 * 77.0))
