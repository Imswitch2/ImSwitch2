"""The tiling reconstructor's Advanced tab: corrections on by default, downsampling first."""

import json
from pathlib import Path

import numpy as np
import pytest

from imswitch.imcommon.algorithms.tile_mosaic import (
    AUTO_DOWNSAMPLE_MAX_SIDE_PX,
    choose_downsample_factor,
    downsample_yx,
    downsampled_plane_shape,
    inspect_dataset,
    nominal_overlap_px,
)
from imswitch.improcess._test import _tiling_timelapse_fixtures as fx
from imswitch.improcess.reconstructors.run import run_reconstruction
from imswitch.improcess.reconstructors.tiling import TilingReconstructor
from imswitch.improcess.reconstructors.tiling.reconstructor import (
    DOWNSAMPLE_AUTO,
    requested_downsample,
)
from imswitch.improcess.workflows.sources import SourceSpec, open_source

CORRECTIONS = ("refine", "stage_positions", "blend", "shading_correction")

# Big enough that a 4x reduction keeps a 20 px overlap to correlate.
TILE, STEP, GRID, MARGIN = (256, 256), (176, 176), (3, 3), 40
PIXEL_UM = 0.5


def _params(**overrides):
    return {**TilingReconstructor.default_params(), **overrides}


@pytest.fixture(scope="module")
def scene():
    # Structure a few reduced pixels wide even at 4x, so the reduced tiles
    # still carry something to align on.
    return fx.smooth_scene((720, 720), seed=11, sigma=6.0)


@pytest.fixture(scope="module")
def jitter():
    return fx.random_jitter(GRID[0] * GRID[1], amplitude=6, seed=4)


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory, scene, jitter):
    return fx.write_tiling(tmp_path_factory.mktemp("mosaic") / "run", scene, nx=GRID[1], ny=GRID[0],
                           tile=TILE, step_px=STEP, jitter=jitter, pixel_um=PIXEL_UM, margin=MARGIN)


def _reconstruct(manifest, **params):
    reconstructor = TilingReconstructor()
    result = run_reconstruction(
        reconstructor, open_source(SourceSpec(path=str(manifest))), _params(**params)
    ).result
    (layout,) = reconstructor._layout_cache.values()
    return result, layout


def _block_mean(image, factor):
    rows, cols = image.shape[0] // factor, image.shape[1] // factor
    return image[:rows * factor, :cols * factor].reshape(rows, factor, cols, factor).mean(axis=(1, 3))


# ----------------------------------------------------------------------------
# Defaults
# ----------------------------------------------------------------------------

def test_every_correction_is_on_by_default_and_downsampling_is_auto():
    defaults = TilingReconstructor.default_params()
    assert all(defaults[key] is True for key in CORRECTIONS)
    assert defaults["downsample"] == DOWNSAMPLE_AUTO
    fields = {f.key: f for f in TilingReconstructor.param_spec()}
    for key in (*CORRECTIONS, "max_shift_px", "downsample"):
        assert fields[key].group == "Advanced" and fields[key].advanced


def test_a_stored_parameter_set_keeps_its_explicit_values(run_dir):
    # What a recording made before this change stored: every correction
    # explicitly, shading off, and no downsample key at all.
    old = {key: value for key, value in _params(shading_correction=False, blend=False).items()
           if key != "downsample"}
    assert requested_downsample(old) == 1          # replays at full resolution, not Auto
    # Replay migrates the recorded version-1 parameters before the runner
    # fills what is missing from today's defaults.
    migrated = TilingReconstructor().migrate_params(old, 1)
    assert migrated["downsample"] == 1 and migrated["shading_correction"] is False
    assert TilingReconstructor().migrate_params({}, 1) == {"shading_correction": False, "downsample": 1}
    result, _layout = _reconstruct(run_dir, **migrated)
    assert result.provenance.shading is None       # shading was not run
    assert result.downsample["factor"] == 1 and not result.downsample["chosen_by_auto"]
    assert result.axis_scales[-1] == pytest.approx(PIXEL_UM)


def test_vignetting_correction_on_by_default_degrades_to_a_note(tmp_path, scene):
    """Three tiles cannot support a shading estimate: skipped with the reason, not an error."""
    manifest = fx.write_tiling(tmp_path / "row", scene, nx=3, ny=1, tile=(96, 96), step_px=(72, 72))
    result, _layout = _reconstruct(manifest)
    assert result.provenance.shading.startswith("skipped:")
    assert "usable tile" in result.provenance.shading
    assert result.provenance_summary()["corrections"]["shading"] == result.provenance.shading


# ----------------------------------------------------------------------------
# The downsampling itself
# ----------------------------------------------------------------------------

def test_downsample_keeps_integer_dtype_rounds_and_clips():
    rng = np.random.default_rng(0)
    image = (rng.random((2, 3, 37, 41)) * 65535).astype(np.uint16)   # C, Z, odd Y/X
    image[0, 0, :8, :8] = 65535                                      # a cliff bicubic overshoots
    small = downsample_yx(image, 4)
    assert small.dtype == np.uint16
    assert small.shape == (2, 3, 9, 10) == (2, 3, *downsampled_plane_shape((37, 41), 4))
    assert small.max() <= 65535 and small.min() >= 0
    # 16-bit data is filtered in float32, so the same float32 input gives the
    # unrounded values.
    floats = downsample_yx(image.astype(np.float32), 4)
    assert floats.dtype == np.float32
    assert downsample_yx(image.astype(np.float64), 4).dtype == np.float64
    np.testing.assert_array_equal(small, np.clip(np.rint(floats), 0, 65535).astype(np.uint16))


def test_downsample_is_anti_aliased_and_matches_the_block_mean():
    scene = fx.smooth_scene((256, 256), seed=2, sigma=8.0)
    for factor in (2, 3, 4):
        small = downsample_yx(scene, factor)
        reference = _block_mean(scene, factor)
        assert small.shape == reference.shape
        inner = (slice(2, -2), slice(2, -2))
        assert np.abs(small[inner] - reference[inner]).max() < 0.02
    # A pixel-scale checkerboard is noise to a 4x reduction: it must average
    # out, not alias into a pattern of its own.
    checker = (np.indices((64, 64)).sum(axis=0) % 2).astype(np.float32)
    assert np.ptp(downsample_yx(checker, 4)[2:-2, 2:-2]) < 0.05
    assert np.allclose(downsample_yx(np.full((30, 30), 7.0, np.float32), 3), 7.0)


def test_downsample_reads_a_lazy_array_one_plane_at_a_time():
    class Lazy:
        shape, dtype = (3, 32, 32), np.dtype(np.uint16)

        def __init__(self):
            self.reads = []

        def __getitem__(self, key):
            self.reads.append(key)
            return np.full((32, 32), key[0] * 100, np.uint16)

    lazy = Lazy()
    small = downsample_yx(lazy, 2)
    assert lazy.reads == [(0,), (1,), (2,)]
    assert small.shape == (3, 16, 16) and small[2].mean() == 200


def test_a_detector_transform_is_expressed_between_the_reduced_grids():
    from imswitch.imcommon.algorithms.detector_transform import parse_detector_transform
    from imswitch.imcommon.algorithms.tile_mosaic import downsample_transform, upsample_transform

    shifted = parse_detector_transform(
        {"kind": "affine", "matrix": [[1.0, 0.0, 12.0], [0.0, 1.0, -8.0], [0.0, 0.0, 1.0]]}, label="t")
    small = downsample_transform(shifted, 4)
    np.testing.assert_allclose(small.as_array()[:2, 2], [3.0, -2.0])     # a shift in reduced px
    np.testing.assert_allclose(upsample_transform(small, 4).as_array(), shifted.as_array())
    # A scaled detector (binning 2 onto the alignment grid) keeps its scale, and
    # a reduced pixel maps to the reduced pixel that covers the same block.
    binned = parse_detector_transform(
        {"kind": "affine", "matrix": [[2.0, 0.0, 0.5], [0.0, 2.0, 0.5], [0.0, 0.0, 1.0]]}, label="b")
    reduced = downsample_transform(binned, 2).as_array()
    np.testing.assert_allclose(np.diag(reduced)[:2], [2.0, 2.0])
    block = lambda i: 2 * i + 0.5                                          # noqa: E731
    for i in (0.0, 3.0, 10.0):
        np.testing.assert_allclose(block(reduced[0, 0] * i + reduced[0, 2]), 2.0 * block(i) + 0.5)


def test_auto_picks_full_resolution_for_a_small_mosaic_and_a_factor_for_a_huge_one():
    assert choose_downsample_factor((3000, 4000))[0] == 1
    factor, reason = choose_downsample_factor((60000, 40000), overlap_px=400)
    assert factor == 8 and 60000 / factor <= AUTO_DOWNSAMPLE_MAX_SIDE_PX and "->" in reason
    # Memory as well as size: three channels of an 8000 px square are 768 MiB,
    # thirty are 7.5 GiB.
    assert choose_downsample_factor((8000, 8000), leading_elements=3)[0] == 1
    assert choose_downsample_factor((8000, 8000), leading_elements=30)[0] == 2
    # Never so far that the overlap is too narrow to align on ...
    factor, reason = choose_downsample_factor((60000, 40000), overlap_px=100)
    assert factor == 3 and "overlap" in reason
    # ... unless there is no refinement to protect.
    assert choose_downsample_factor((60000, 40000), overlap_px=100, refine=False)[0] == 8


def test_the_overlap_the_auto_rule_protects_comes_from_the_layout(run_dir):
    index, _ = inspect_dataset(run_dir)
    positions = [(cy * STEP[0], cx * STEP[1]) for cy in range(GRID[0]) for cx in range(GRID[1])]
    assert nominal_overlap_px(positions, [TILE] * len(positions)) == TILE[0] - STEP[0]


# ----------------------------------------------------------------------------
# Reconstruction at a reduced resolution
# ----------------------------------------------------------------------------

@pytest.mark.parametrize("factor", [1, 2, 4])
def test_a_downsampled_mosaic_is_the_block_reduced_ground_truth(run_dir, scene, jitter, factor):
    result, layout = _reconstruct(run_dir, downsample=factor, shading_correction=False)
    full, _ = _reconstruct(run_dir, downsample=1, shading_correction=False) if factor > 1 else (result, None)

    # Shape about 1/N, pixel size times N, all recorded.
    assert all(abs(a - b / factor) <= 2 for a, b in zip(result.data.shape, full.data.shape))
    assert result.axis_scales == pytest.approx([PIXEL_UM * factor] * 2)
    record = result.downsample
    assert record["factor"] == factor and record["requested"] == factor
    assert record["pixel_size_yx_um"] == pytest.approx([PIXEL_UM * factor] * 2)
    assert result.provenance_summary()["downsample"]["factor"] == factor
    assert result.metadata["tiling_downsample"]["factor"] == factor

    # Tiles land where they really are, in physical units, within about one
    # reduced pixel.
    truth = fx.true_positions(GRID[1], GRID[0], STEP, jitter, MARGIN)
    solved = {tile: (row * factor, col * factor) for tile, (row, col) in layout.positions_yx.items()}
    assert layout.report.accepted
    assert fx.layout_error(solved, truth, GRID[1], GRID[0]) * PIXEL_UM <= 1.0 * factor * PIXEL_UM

    # The pixels are the ground truth reduced by block means. Reduced pixel
    # (i, j) is centred on recorded alignment-grid pixel f*(origin+i) + (f-1)/2,
    # and tile 0 (the anchor) sits at the scene's margin.
    origin = np.asarray(result.output_origin_yx)
    assert layout.positions_yx[0] == (0.0, 0.0)
    start = MARGIN + factor * origin
    rows, cols = result.data.shape
    expected = _block_mean(scene[start[0]:start[0] + rows * factor, start[1]:start[1] + cols * factor], factor)
    mosaic = (result.data[:expected.shape[0], :expected.shape[1]] - 1000.0) / 4000.0
    inner = (slice(3, -3), slice(3, -3))
    error = np.abs(mosaic[inner] - expected[inner])
    assert np.median(error) < 0.01 and np.percentile(error, 99) < 0.05


def test_auto_records_its_choice_and_reproduces_it(run_dir):
    result, _layout = _reconstruct(run_dir)                         # the defaults: Auto
    assert result.downsample["factor"] == 1 and result.downsample["chosen_by_auto"]
    assert result.downsample["requested"] == "auto" and result.downsample["rule"]


def _write_multichannel_run(folder: Path, scene, factor_check=2.0):
    """Two-channel payloads (C, Y, X) beside single-plane alignment images."""
    import tifffile

    folder.mkdir(parents=True, exist_ok=True)
    tile, step = (128, 128), (96, 96)
    entries = []
    for tile_id, (cx, cy) in enumerate(fx.grid_cells(2, 2)):
        row, col = MARGIN + cy * step[0], MARGIN + cx * step[1]
        patch = scene[row:row + tile[0], col:col + tile[1]] * 4000.0 + 1000.0
        alignment = folder / f"align_{tile_id}.tiff"
        payload = folder / f"payload_{tile_id}.tiff"
        tifffile.imwrite(alignment, patch.astype(np.uint16))
        tifffile.imwrite(payload, np.stack([patch, patch * factor_check]).astype(np.uint16),
                         photometric="minisblack")
        entries.append({
            "grid": [cx, cy], "stage_um": [cx * step[1] * PIXEL_UM, cy * step[0] * PIXEL_UM],
            "pixel_xy": [float(cx * step[1]), float(cy * step[0])],
            "alignment": {"detector": "Cam", "filename": alignment.name, "axes": "YX",
                          "stored_axes": "YX", "shape": list(tile), "stored_shape": list(tile)},
            "payloads": {"Cam": {"path": payload.name, "group": None, "detector": "Cam", "axes": "CYX",
                                 "stored_axes": "CYX", "shape": [2, *tile], "stored_shape": [2, *tile],
                                 "generation": 1, "complete": True, "transform_to_alignment": "identity"}},
        })
    (folder / "tiles.json").write_text(json.dumps({
        "format": "imswitch-tiling/2", "pixel_size_um": {"y": PIXEL_UM, "x": PIXEL_UM}, "z_step_um": 0.0,
        "orientation": {"flip_x": False, "flip_y": False, "swap_axes": False}, "tiles": entries,
    }), encoding="utf-8")
    return folder / "tiles.json"


def test_multichannel_tiles_are_reduced_in_y_and_x_only(tmp_path, scene):
    manifest = _write_multichannel_run(tmp_path / "cyx", scene)
    full, _ = _reconstruct(manifest, downsample=1, refine=False, shading_correction=False)
    half, _ = _reconstruct(manifest, downsample=2, refine=False, shading_correction=False)
    assert half.axis_labels == full.axis_labels == ["C", "Y", "X"]
    assert half.data.shape[0] == 2
    assert half.data.shape[1:] == tuple(s // 2 for s in full.data.shape[1:])
    assert half.axis_scales == pytest.approx([1.0, 2 * PIXEL_UM, 2 * PIXEL_UM])
    ratio = (half.data[1] / np.maximum(half.data[0], 1.0))[4:-4, 4:-4]
    assert np.median(ratio) == pytest.approx(2.0, rel=1e-3)


def test_a_timelapse_is_downsampled_once_for_every_timepoint(tmp_path):
    scene = fx.smooth_scene((400, 400), seed=3, sigma=4.0)
    manifest = fx.write_timelapse(tmp_path / "tl", scene, 2, nx=2, ny=2, tile=(128, 128), step_px=(80, 80))
    full = run_reconstruction(TilingReconstructor(), open_source(SourceSpec(path=str(manifest))),
                              _params(downsample=1)).result
    half = run_reconstruction(TilingReconstructor(), open_source(SourceSpec(path=str(manifest))),
                              _params(downsample=2)).result
    assert half.data.shape[0] == full.data.shape[0] == 2
    assert all(abs(a - b / 2) <= 2 for a, b in zip(half.data.shape[-2:], full.data.shape[-2:]))
    assert half.timelapse["downsample"]["factor"] == 2
    assert half.axis_scales[-1] == pytest.approx(2 * full.axis_scales[-1])


# ----------------------------------------------------------------------------
# The panel
# ----------------------------------------------------------------------------

def test_the_advanced_tab_holds_every_correction_and_round_trips(qtbot):
    from qtpy import QtWidgets

    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    widget = TilingReconstructor().make_param_widget(parent)
    tabs = [widget.tabs.tabText(i) for i in range(widget.tabs.count())]
    assert tabs == ["Basic", "Advanced"]
    for control in (widget.refineCheck, widget.stageCheck, widget.blendCheck, widget.shadingCheck,
                    widget.maxShiftSpin, widget.downsampleCombo):
        assert widget.advancedTab.isAncestorOf(control)
        assert not widget.basicTab.isAncestorOf(control)
    assert widget.basicTab.isAncestorOf(widget.detectorCombo)
    assert all(box.isChecked() for box in (widget.refineCheck, widget.stageCheck,
                                           widget.blendCheck, widget.shadingCheck))
    assert widget.get_values() == TilingReconstructor.default_params()

    changed = _params(refine=False, blend=False, shading_correction=False, stage_positions=False,
                      max_shift_px=12.0, downsample=4, project=True, project_z=True,
                      time_alignment="shared+drift", reference_timepoint=2, drift_smoothing=3,
                      max_drift_px=9.0)
    widget.set_values(changed)
    assert widget.get_values() == changed
    # A set without the newer keys leaves them where they were.
    widget.set_values({"refine": True})
    assert widget.get_values() == {**changed, "refine": True}
    widget.set_values({"downsample": 5})                     # not a listed choice: added
    assert widget.get_values()["downsample"] == 5


def test_the_panel_says_what_auto_will_do(qtbot, run_dir):
    from imswitch.improcess.model import DataObj
    from imswitch.imcommon.algorithms.tile_mosaic import manifest_fingerprint
    from qtpy import QtWidgets

    index, completeness = inspect_dataset(run_dir)
    data_obj = DataObj.fromMetadataSource("run", run_dir, "tiling-manifest", index)
    data_obj.sourceSummary = completeness
    data_obj.sourceFingerprint = manifest_fingerprint(run_dir)
    parent = QtWidgets.QWidget()
    qtbot.addWidget(parent)
    widget = TilingReconstructor().make_param_widget(parent)
    widget.set_source_inspection(TilingReconstructor().inspect_source(data_obj))
    assert widget.downsampleNote.text().startswith("Auto: full resolution")
    widget.set_values({"downsample": 2})
    assert "2× smaller" in widget.downsampleNote.text()
    assert f"{2 * PIXEL_UM:.3g} µm/px" in widget.downsampleNote.text()
    assert "downsampled 2×" in widget.sourceStatus.text()
