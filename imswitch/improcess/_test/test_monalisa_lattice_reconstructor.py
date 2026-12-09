"""Tests for the MoNaLISA lattice reconstructor plugin."""

import os
import types

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy import QtWidgets  # noqa: E402

from imswitch.improcess._test._monalisa_synthetic import (  # noqa: E402
    make_physical_scan,
    make_scan,
)
from imswitch.improcess.reconstructors.base import (  # noqa: E402
    CancellationToken,
    ReconstructionCancelled,
    ReconstructionContext,
)
from imswitch.improcess.reconstructors.monalisa_lattice import (  # noqa: E402
    MonalisaLatticeReconstructor,
)
from imswitch.improcess.reconstructors.monalisa_lattice.result import (  # noqa: E402
    MonalisaLatticeResult,
)
from imswitch.improcess.reconstructors.monalisa_lattice.scan import (  # noqa: E402
    layout_scan,
    override_layout_z,
    recorded_scan,
    stage_count_scan,
)
from imswitch.imcommon.model.acquisition_layout import (  # noqa: E402
    ACQUISITION_LAYOUT_SCHEMA,
    PAYLOAD_DETECTOR_FRAME_STREAM,
    AcquisitionLayout,
    AcquisitionLoop,
    TraversalRule,
)
from imswitch.improcess.model.acquisition_layout_resolver import (  # noqa: E402
    ResolvedAcquisitionLayout,
)


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _recording(frames, attrs=None, name="scan"):
    return types.SimpleNamespace(
        name=name, data=frames, attrs=dict(attrs or {}), numFrames=frames.shape[0]
    )


def _attrs(length_um=(0.69, 0.69), step_um=0.03):
    return {
        "ScanStage:axis_length": np.array([*length_um, 0.0]),
        "ScanStage:axis_step_size": np.array([step_um, step_um, 0.1]),
    }


def _params(**changes):
    return {**MonalisaLatticeReconstructor.default_params(), **changes}


def _loop(kind, count, step_um=None, direction=1, labels=()):
    scan = kind.startswith("scan_")
    return AcquisitionLoop(
        kind, kind, count, step=step_um, unit="um" if step_um else None,
        direction=direction if scan else None, labels=labels,
    )


def _resolved(loops, provenance="recorded"):
    """A resolved layout of ``loops`` (outermost first), every loop forward."""
    layout = AcquisitionLayout(
        schema=ACQUISITION_LAYOUT_SCHEMA,
        payload_kind=PAYLOAD_DETECTOR_FRAME_STREAM,
        detector="Cam",
        storage_axes=("frame", "detector_y", "detector_x"),
        event_loops=tuple(loops),
        traversal=tuple(TraversalRule(loop.id, "forward") for loop in loops),
        provenance=provenance,
    )
    return ResolvedAcquisitionLayout(
        layout=layout,
        source="explicit-metadata" if provenance == "recorded" else "scan-stage-legacy",
        confidence="certain" if provenance == "recorded" else "high",
    )


def _recorded(frames, loops, name="scan", provenance="recorded"):
    return types.SimpleNamespace(
        name=name, data=frames, attrs={}, numFrames=frames.shape[0],
        acquisition_layout=_resolved(loops, provenance),
    )


def _planes(scan, factors):
    """The frames of one scan repeated as planes of different brightness."""
    return np.concatenate([scan.frames * factor for factor in factors])


def _interior(image, margin=20):
    return image[..., margin:-margin, margin:-margin]


PLAIN = dict(frame_gain=False, cell_offsets=False, reassignment="off")


def test_stage_count_override_keeps_y_fast_and_direction():
    from imswitch.improcess.reconstructors.monalisa.scan_frame import orient_recorded_index

    resolved = _resolved([_loop("scan_z", 2, 0.15), _loop("scan_x", 3, 0.04),
                          _loop("scan_y", 4, 0.08, direction=-1)])
    # Override only X; leave Y, Z and recorded traversal intact.
    scan = stage_count_scan(resolved, {}, 24, {"scan_steps_x": 3})
    assert scan.counts == (3, 4)
    assert scan.in_plane_shape == (4, 3)
    assert scan.num_planes == 2
    np.testing.assert_array_equal(scan.index[:5], [[0, 3], [0, 2], [0, 1], [0, 0], [1, 3]])
    np.testing.assert_array_equal(orient_recorded_index(scan.index[:2], "-y+x"),
                                  [[3, 0], [2, 0]])
    corrected = stage_count_scan(resolved, {}, 24, {"scan_steps_x": 4, "scan_steps_y": 3})
    assert corrected.counts == (4, 3)
    assert corrected.in_plane_shape == (3, 4)
    np.testing.assert_array_equal(corrected.index[:4], [[0, 2], [0, 1], [0, 0], [1, 2]])
    assert corrected.num_planes == 2
    with pytest.raises(ValueError, match="recorded frame count"):
        stage_count_scan(resolved, {}, 24, {"scan_steps_x": 5})


def test_stage_count_override_without_layout_has_stage_coordinates():
    scan = stage_count_scan(None, {}, 24, {"scan_steps_x": 3, "scan_steps_y": 4, "scan_steps_z": 2})
    assert scan.in_plane_shape == (3, 4)
    assert scan.num_planes == 2
    assert scan.num_time == 1
    np.testing.assert_array_equal(scan.index[:4], [[0, 0], [1, 0], [2, 0], [0, 1]])
    np.testing.assert_array_equal(scan.frames_of(1), np.arange(12, 24))


class TestRecordedScan:
    @pytest.mark.parametrize(
        "length, step, frames, expected",
        [
            ((0.69, 0.69), 0.03, 576, (24, 24)),       # 23 steps, 24 positions
            ((0.815, 0.815), 0.035, 576, (24, 24)),
            ((0.625, 0.625), 0.035, 324, (18, 18)),
            ((0.53, 1.1), 0.035, 512, (16, 32)),       # the diamond's brick
        ],
    )
    def test_the_recordings(self, length, step, frames, expected):
        scan = recorded_scan(_attrs(length, step), frames)
        assert (scan.num_fast, scan.num_slow) == expected
        assert scan.num_stacks == 1
        assert scan.step_nm == pytest.approx(step * 1000)

    def test_counts_written_by_the_scan_are_taken_first(self):
        attrs = {**_attrs(), "ScanTTL:Nx": 12, "ScanTTL:Ny": 10}
        scan = recorded_scan(attrs, 240)
        assert (scan.num_fast, scan.num_slow, scan.num_stacks) == (12, 10, 2)

    def test_what_is_set_wins(self):
        scan = recorded_scan(_attrs(), 512, num_fast=16, num_slow=32, step_nm=35.0)
        assert (scan.num_fast, scan.num_slow, scan.step_nm) == (16, 32, 35.0)

    def test_frames_that_make_no_scan(self):
        with pytest.raises(ValueError, match="square"):
            recorded_scan({}, 500)
        with pytest.raises(ValueError, match="number of scans"):
            recorded_scan({}, 500, num_fast=16, num_slow=32)
        with pytest.raises(ValueError, match="both"):
            recorded_scan({}, 484, num_fast=22)

    def test_line_step_conditions_are_refused(self):
        with pytest.raises(ValueError, match="line-step"):
            recorded_scan({**_attrs(), "ScanTTL:n_linesteps": 2}, 1152)


class TestPlugin:
    def test_the_panel_shows_the_scan_of_the_recording(self, qapp):
        plugin = MonalisaLatticeReconstructor()
        widget = plugin.make_param_widget(QtWidgets.QWidget())
        before = widget.get_values()
        widget.load_from_attrs(_attrs(), _recording(np.zeros((576, 4, 4))))
        assert "24 x 24 steps of 30 nm" in widget.p.param("Recording").value()
        assert widget.get_values() == before
        widget.setOutputPixelSize(30.0)
        assert widget.p.param("Output pixel").value() == "0.03 µm"
        widget.setOutputPixelSize((30.0, 35.0))
        assert widget.p.param("Output pixel").value() == "Y 0.03 / X 0.035 µm"
        widget.setOutputPixelSize(None)
        assert widget.p.param("Output pixel").value() == ""
        widget.load_from_attrs({}, _recording(np.zeros((500, 4, 4))))
        assert "square" in widget.p.param("Recording").value()
        assert widget.get_values()["reuse_localization"] is False
        widget.p.param("Estimator", "Reuse last localization").setValue(True)
        assert widget.get_values()["reuse_localization"] is True


class TestFociPreview:
    def test_the_panel_has_the_checkbox(self, qapp):
        parent = QtWidgets.QWidget()
        widget = MonalisaLatticeReconstructor().make_param_widget(parent)
        assert widget.previewCheckbox.text() == "Show found foci"
        seen = []
        widget.sigPreviewToggled.connect(seen.append)
        widget.previewCheckbox.setChecked(True)
        assert seen == [True]
        widget.setPreviewStatus("3600 foci")
        assert widget.previewStatusLabel.text() == "3600 foci"

    def test_the_preview_draws_the_foci_of_the_recording(self):
        scan = make_scan()
        plugin = MonalisaLatticeReconstructor()
        recording = _recording(scan.frames)
        preview = plugin.detection_preview(recording, scan.frames[0], _params())
        rows, cols = scan.frames.shape[1:]
        inside = (
            (scan.focus_x >= 0) & (scan.focus_x < cols)
            & (scan.focus_y >= 0) & (scan.focus_y < rows)
        )
        assert preview.x.size == inside.sum()
        from scipy.spatial import cKDTree

        distance, _ = cKDTree(np.column_stack([preview.x, preview.y])).query(
            np.column_stack([scan.focus_x[inside], scan.focus_y[inside]])
        )
        assert np.max(distance) < 0.5
        assert "foci" in preview.status and "frame" in preview.status
        assert preview.marker == "point"
        # Found once per recording, kept for the next frame on screen.
        finding = plugin._preview_cache[1]
        again = plugin.detection_preview(recording, scan.frames[1], _params())
        assert plugin._preview_cache[1] is finding
        np.testing.assert_array_equal(again.x, preview.x)
        assert plugin.detection_preview(None, scan.frames[0], _params()) is None

    def test_the_controller_draws_what_the_plugin_finds(self):
        from types import SimpleNamespace

        from imswitch.improcess.controller.ReconstructorManagerController import (
            ReconstructorManagerController,
        )

        class _Sig:
            def __init__(self):
                self.emitted = []

            def emit(self, *args):
                self.emitted.append(args)

        scan = make_scan()
        recording = _recording(scan.frames)
        ctrl = ReconstructorManagerController.__new__(ReconstructorManagerController)
        ctrl._main = SimpleNamespace(
            _activeReconstructor=MonalisaLatticeReconstructor(),
            _currentDataObj=recording,
            dataFrameController=SimpleNamespace(getDisplayedImage2D=lambda: scan.frames[0]),
        )
        statuses = []
        ctrl._previewWidget = SimpleNamespace(
            previewCheckbox=SimpleNamespace(isChecked=lambda: True),
            get_values=lambda: _params(),
            setPreviewStatus=statuses.append,
        )
        ctrl._commChannel = SimpleNamespace(
            sigDetectionPreviewUpdated=_Sig(),
            sigDetectionPreviewVisibilityChanged=_Sig(),
            sigDetectionPreviewStyleChanged=_Sig(),
        )
        ctrl._logger = SimpleNamespace(debug=lambda *a, **k: None)

        ctrl._updatePreview()
        (x, y), = ctrl._commChannel.sigDetectionPreviewUpdated.emitted
        assert x.size > 50 and x.size == y.size
        # Drawn as dots on the foci, as the classic pattern grid is.
        assert ctrl._commChannel.sigDetectionPreviewStyleChanged.emitted == [("point",)]
        assert statuses and "foci" in statuses[-1]

        # Frames without a pattern: the reason goes to the status line.
        ctrl._main._currentDataObj = _recording(
            np.random.default_rng(0).normal(100, 3, (40, 64, 64)).astype(np.float32),
            name="noise",
        )
        ctrl._updatePreview()
        x, y = ctrl._commChannel.sigDetectionPreviewUpdated.emitted[-1]
        assert x.size == 0
        assert statuses[-1].startswith("Preview:")


class TestReconstruction:
    def test_a_recording_without_metadata(self):
        scan = make_scan(noise="poisson")
        result = MonalisaLatticeReconstructor().process(
            _recording(scan.frames), _params()
        )
        assert isinstance(result, MonalisaLatticeResult)
        assert result.axis_labels == ["Y", "X"]
        assert result.scale_unit == "px"
        layers = [layer.component for layer in result.display_layers()]
        assert layers == ["reconstruction", "background"]
        assert np.all(np.isfinite(result.data))
        assert result.diagnostics["orientation"] == "+x+y"
        assert result.diagnostics["foci"] > 40

    def test_the_image_is_the_pipelines(self):
        from imswitch.improcess.reconstructors.monalisa.pipeline import (
            PipelineParams,
            reconstruct_scan,
        )

        scan = make_scan()
        result = MonalisaLatticeReconstructor().process(
            _recording(scan.frames), _params(**PLAIN)
        )
        direct = reconstruct_scan(
            scan.frames, None, (22, 22),
            PipelineParams(reassignment="off", frame_gain="off", cell_offsets="off"),
        )
        np.testing.assert_allclose(
            result.data, np.nan_to_num(direct.amplitude.image), rtol=1e-6
        )

    def test_the_scale_comes_from_the_scan_step(self):
        scan = make_scan()
        result = MonalisaLatticeReconstructor().process(
            _recording(scan.frames, _attrs((0.735, 0.735), 0.035)), _params(**PLAIN)
        )
        assert result.scale_unit == "nm"
        assert result.axis_scales == pytest.approx([35.0, 35.0])
        assert result.output_pixel_size_nm == pytest.approx(35.0)
        assert result.diagnostics["output pixel (µm)"] == pytest.approx(0.035)
        # 22 steps of 35 nm across a period of 11 px.
        assert result.diagnostics["camera pixel (nm)"] == pytest.approx(70.0, abs=0.1)

    def test_the_resolution_to_expect_follows_from_the_shift_factor(self):
        """sigma_e = sqrt(alpha) * sigma_spot: the width of the placed PSF."""
        wide = make_physical_scan(cells=10, sigma_e=1.2, sigma_d=1.5, seed=3)
        result = MonalisaLatticeReconstructor().process(
            _recording(wide.frames), _params()
        )
        assert result.diagnostics["image"] == "reassigned"
        excitation = result.diagnostics["excitation FWHM (px)"]
        assert excitation == pytest.approx(2.355 * 1.2, rel=0.2)
        expected = result.diagnostics["expected resolution (px)"]
        assert expected == pytest.approx(excitation * np.sqrt(1 - wide.alpha), rel=0.2)
        assert expected < excitation
        # In nanometres when the camera pixel is known, and the row is an
        # upper bound when the foci are confined.
        confined = MonalisaLatticeReconstructor().process(
            _recording(make_scan().frames, _attrs((0.735, 0.735), 0.035)), _params()
        )
        assert confined.diagnostics["image"] == "amplitudes placed"
        if "excitation FWHM (nm)" in confined.diagnostics:
            row = confined.diagnostics["excitation FWHM (nm)"]
            assert isinstance(row, str) and row.startswith("below")

    def test_a_fixed_shift_factor(self):
        wide = make_physical_scan(cells=10, sigma_e=1.2, sigma_d=1.5, seed=3)
        result = MonalisaLatticeReconstructor().process(
            _recording(wide.frames), _params(reassignment="fixed", shift_factor=0.3)
        )
        assert result.diagnostics["image"] == "reassigned"
        assert "shift factor" not in result.diagnostics

    def test_several_scans_make_a_time_axis(self):
        scan = make_scan(steps=(11, 11), background=0.0)
        frames = np.concatenate([scan.frames, 2.0 * scan.frames])
        result = MonalisaLatticeReconstructor().process(
            _recording(frames),
            _params(scan_steps_fast=11, scan_steps_slow=11, **PLAIN),
        )
        assert result.axis_labels == ["T", "Y", "X"]
        assert result.data.shape[0] == 2
        inner = (slice(20, -20), slice(20, -20))
        ratio = result.data[1][inner] / result.data[0][inner]
        assert np.median(ratio) == pytest.approx(2.0, rel=0.02)

    def test_the_diagnostics_are_rows_of_a_table(self):
        result = MonalisaLatticeReconstructor().process(
            _recording(make_scan().frames), _params()
        )
        rows = result.table_records()
        assert result.table_columns() == ["result", "quantity", "value"]
        assert {row["quantity"] for row in rows} >= {
            "scan", "foci", "spot sigma (px)", "orientation", "image", "time (s)"
        }
        assert all(row["result"] == result.name for row in rows)


class TestOutputs:
    @pytest.fixture(scope="class")
    @classmethod
    def result(cls):
        scan = make_physical_scan(cells=10, sigma_e=1.2, sigma_d=1.5, seed=3)
        return MonalisaLatticeReconstructor().process(
            _recording(scan.frames),
            _params(sharpen=True, pinhole_stack=True),
        )

    def test_the_layers(self, result):
        layers = {layer.component: layer for layer in result.display_layers()}
        assert list(layers) == ["reconstruction", "sharpened", "background", "pinholes"]
        assert layers["reconstruction"].visible
        assert not layers["pinholes"].visible
        shapes = {np.shape(layer.data) for layer in layers.values()}
        assert len(shapes) == 1
        for layer in layers.values():
            assert layer.axis_labels == ["Pinhole", "Y", "X"]
            low, high = layer.display_levels
            assert np.isfinite(low) and high > low

    def test_one_image_per_pixel_of_the_footprint(self, result):
        radius = 2.5 * result.diagnostics["spot sigma (px)"]
        span = np.arange(-9, 10)
        expected = int(np.sum(np.add.outer(span**2, span**2) <= radius**2))
        assert result.pinholes.shape == (expected, *result.data.shape)
        dx, dy = result.pinhole_offsets
        assert (dx[0], dy[0]) == (0, 0)
        assert result.diagnostics["pinhole stack"] == f"{expected} pinholes"

    def test_the_mean_of_the_stack_shows_the_structure(self, result):
        """The images are raw and lie on each other: their mean is an image
        of the specimen on the background of the frames."""
        mean = result.pinholes.mean(axis=0)
        inner = (slice(20, -20), slice(20, -20))
        assert np.corrcoef(mean[inner].ravel(), result.data[inner].ravel())[0, 1] > 0.85
        assert np.median(mean[inner]) > 15.0           # the background is in it
        central = result.pinholes[0][inner]
        assert np.corrcoef(central.ravel(), mean[inner].ravel())[0, 1] > 0.9

    def test_the_reconstruction_is_the_same_at_every_pinhole(self, result):
        layer = result.display_layers()[0]
        assert np.shares_memory(layer.data, result.data)
        np.testing.assert_array_equal(layer.data[0], layer.data[-1])


class TestLayoutScan:
    """What the lattice reconstructor reads from an acquisition layout."""

    def test_a_scan_of_y_and_z(self):
        # The ML2 rig's recording: X one position (outermost), 25 Z planes,
        # 19 Y steps running backwards.
        loops = [
            _loop("scan_x", 1, 1.0), _loop("scan_z", 25, 0.04),
            _loop("scan_y", 19, 0.04, direction=-1),
        ]
        scan = layout_scan(_resolved(loops), 475)
        assert scan.counts == (1, 19)
        assert (scan.num_planes, scan.num_time, scan.num_stacks) == (25, 1, 25)
        assert scan.frames_per_stack == 19
        assert scan.fast_axis == "y"
        assert scan.in_plane_shape == (19, 1)
        assert scan.step_nm == (None, pytest.approx(40.0))
        assert scan.plane_step_nm == pytest.approx(40.0)
        assert scan.scanned_axes == ("y",)
        # Frame k is step k % 19 of plane k // 19, with y running backwards.
        k = np.arange(475)
        np.testing.assert_array_equal(scan.stack, k // 19)
        np.testing.assert_array_equal(scan.index[:, 0], 0)
        np.testing.assert_array_equal(scan.index[:, 1], 18 - k % 19)
        np.testing.assert_array_equal(scan.logical[:, 1], k % 19)
        np.testing.assert_array_equal(scan.frames_of(3), np.arange(57, 76))
        fast, slow = scan.gain_positions(3)
        np.testing.assert_array_equal(fast, np.arange(19))
        np.testing.assert_array_equal(slow, 0)
        assert scan.describe() == (
            "x: not scanned, y: 19 steps of 40 nm, 25 Z planes of 40 nm "
            "(acquisition layout)"
        )

    def test_manual_z_count_repartitions_only_contiguous_stacks(self):
        loops = [_loop("time", 4), _loop("scan_y", 3, 0.035),
                 _loop("scan_x", 2, 0.035)]
        scan = layout_scan(_resolved(loops), 24)
        overridden = override_layout_z(scan, 2)
        assert overridden.stack_shape == (2, 1, 2)
        assert overridden.frames_per_stack == 6
        np.testing.assert_array_equal(overridden.frames_of(3), np.arange(18, 24))
        with pytest.raises(ValueError, match="cannot form"):
            override_layout_z(scan, 3)

    def test_timepoints_and_planes_make_stacks(self):
        loops = [
            _loop("time", 2), _loop("scan_z", 3, 0.1),
            _loop("scan_y", 4, 0.03), _loop("scan_x", 5, 0.03),
        ]
        scan = layout_scan(_resolved(loops), 2 * 3 * 4 * 5)
        assert (scan.num_time, scan.num_planes, scan.num_stacks) == (2, 3, 6)
        assert scan.fast_axis == "x" and scan.in_plane_shape == (5, 4)
        assert scan.step_nm == (pytest.approx(30.0), pytest.approx(30.0))
        # Stack t * planes + z, frames in storage order.
        np.testing.assert_array_equal(scan.frames_of(4), 4 * 20 + np.arange(20))
        assert "2 timepoints" in scan.describe() and "3 Z planes" in scan.describe()

    def test_what_is_not_a_scan_of_the_cell(self):
        assert layout_scan(None, 10) is None
        # Conditions are stacks of their own, numbered (t, c, z).
        coloured = layout_scan(_resolved([
            _loop("condition", 2, labels=("a", "b")), _loop("scan_y", 4, 0.03),
            _loop("scan_x", 5, 0.03),
        ]), 40)
        assert (coloured.num_conditions, coloured.condition_labels) == (2, ("a", "b"))
        assert coloured.stack_shape == (1, 2, 1) and coloured.num_stacks == 2
        np.testing.assert_array_equal(coloured.frames_of(1), np.arange(20, 40))
        with pytest.raises(ValueError, match="neither camera axis"):
            layout_scan(_resolved([_loop("scan_z", 4, 0.1)]), 4)
        with pytest.raises(ValueError, match="records 20 frames"):
            layout_scan(_resolved([_loop("scan_y", 4, 0.03), _loop("scan_x", 5, 0.03)]), 21)
        # A loop this reconstructor cannot place: declared, it is an error;
        # inferred, the attributes get their chance.
        strange = [_loop("repeat", 2), _loop("scan_y", 4, 0.03), _loop("scan_x", 5, 0.03)]
        with pytest.raises(ValueError, match="repeat"):
            layout_scan(_resolved(strange), 40)
        assert layout_scan(_resolved(strange, provenance="legacy-adapter"), 40) is None


class TestRecordedScans:
    """Recordings whose acquisition layout places their frames."""

    def test_an_xy_scan_is_the_raster_reconstruction(self):
        scan = make_scan(steps=(22, 22))
        loops = [_loop("scan_y", 22, 0.035), _loop("scan_x", 22, 0.035)]
        placed = MonalisaLatticeReconstructor().process(
            _recorded(scan.frames, loops), _params(**PLAIN)
        )
        raster = MonalisaLatticeReconstructor().process(
            _recording(scan.frames, _attrs((0.735, 0.735), 0.035)), _params(**PLAIN)
        )
        assert placed.axis_labels == ["Y", "X"]
        assert placed.diagnostics["orientation"] == "+x+y"
        assert placed.diagnostics["frames placed by"] == "acquisition layout"
        assert placed.diagnostics["orientation, lead over the next"] > 0.3
        assert "acquisition layout" in placed.diagnostics["scan"]
        np.testing.assert_allclose(placed.data, raster.data, rtol=1e-5, atol=1e-5)
        assert placed.axis_scales == pytest.approx([35.0, 35.0])
        assert placed.diagnostics["camera pixel (nm)"] == pytest.approx(70.0, abs=0.1)

    def test_the_stage_may_lie_against_the_camera_either_way(self):
        """The layout says the index runs forwards along y; whether that is
        up or down the camera is read from the frames, as for a raster."""
        for orientation in ("+x-y", "-x+y", "+y+x"):
            scan = make_scan(steps=(22, 22), orientation=orientation)
            loops = [_loop("scan_y", 22, 0.035), _loop("scan_x", 22, 0.035)]
            placed = MonalisaLatticeReconstructor().process(
                _recorded(scan.frames, loops), _params(**PLAIN)
            )
            raster = MonalisaLatticeReconstructor().process(
                _recording(scan.frames), _params(orientation=orientation, **PLAIN)
            )
            assert placed.diagnostics["orientation"] == orientation
            np.testing.assert_allclose(placed.data, raster.data, rtol=1e-5, atol=1e-5)

    def test_a_reversed_axis_is_the_same_image(self):
        """The lines recorded last to first, and declared so, are the same
        positions: the image must not change."""
        scan = make_scan(steps=(22, 22))
        lines = scan.frames.reshape(22, 22, *scan.frames.shape[1:])
        backwards = lines[::-1].reshape(scan.frames.shape)
        forward = MonalisaLatticeReconstructor().process(
            _recorded(scan.frames, [_loop("scan_y", 22, 0.035), _loop("scan_x", 22, 0.035)]),
            _params(**PLAIN),
        )
        reversed_y = MonalisaLatticeReconstructor().process(
            _recorded(backwards, [
                _loop("scan_y", 22, 0.035, direction=-1), _loop("scan_x", 22, 0.035),
            ]),
            _params(**PLAIN),
        )
        np.testing.assert_allclose(reversed_y.data, forward.data, rtol=1e-5, atol=1e-5)

    def test_a_scan_of_y_and_z(self):
        """One camera axis scanned, planes along Z: an image per plane whose
        X axis is one pixel per lattice cell."""
        from imswitch.improcess.reconstructors.monalisa.pipeline import (
            PipelineParams,
            reconstruct_scan,
        )

        line = make_scan(steps=(1, 22))
        frames = _planes(line, (1.0, 2.0, 0.5))
        loops = [_loop("scan_z", 3, 0.1), _loop("scan_y", 22, 0.035)]
        # Reassignment left at "auto": a scan of one axis cannot measure it.
        result = MonalisaLatticeReconstructor().process(
            _recorded(frames, loops), _params(frame_gain=False, cell_offsets=False)
        )
        assert result.axis_labels == ["Z", "Y", "X"]
        rows, cols = result.data.shape[1:]
        assert result.data.shape[0] == 3
        assert 190 <= rows <= 194                   # 96 px over steps of 0.5 px
        assert 9 <= cols <= 11                      # 96 px over cells of 11 px
        # Z 100 nm, Y the 35 nm step, X one period: 11 px of 70 nm. In
        # nanometres, as every MoNaLISA result: switching between them in
        # the viewer must not move the scale bar.
        assert result.axis_scales == pytest.approx([100.0, 35.0, 770.0], rel=1e-3)
        assert result.scale_unit == "nm"
        assert result.output_pixel_size_nm == pytest.approx((35.0, 770.0), rel=1e-3)
        assert result.diagnostics["coverage of the cell"].startswith("0 holes, 0 overlaps of 22")
        assert result.diagnostics["raster from the lattice"] == (
            "x: one period, y: the period over the steps"
        )
        assert result.diagnostics["orientation"] in ("+x+y", "-x+y")
        assert result.diagnostics["reassignment axes"] == "y only"
        assert result.diagnostics["output pixel (µm)"] == "Y 0.035 / X 0.77"
        # The planes are the same image at their brightness.
        inner = (slice(20, -20), slice(1, -1))
        for plane, factor in zip(result.data, (1.0, 2.0, 0.5)):
            ratio = plane[inner] / result.data[0][inner]
            assert np.median(ratio) == pytest.approx(factor, rel=0.02)
        # And a plane is the pipeline's own reconstruction of it. The spot
        # width is calibrated on the mean and variance of every frame, so
        # the planes must be alike for the calibration to be the same.
        alike = MonalisaLatticeReconstructor().process(
            _recorded(_planes(line, (1.0, 1.0, 1.0)), loops), _params(**PLAIN)
        )
        direct = reconstruct_scan(
            line.frames, None, (1, 22),
            PipelineParams(reassignment="off", frame_gain="off", cell_offsets="off"),
            orientation="+x+y",
        )
        for plane in alike.data:
            np.testing.assert_allclose(
                plane, np.nan_to_num(direct.amplitude.image), rtol=1e-5, atol=1e-5
            )

    def test_a_scan_of_x_y_and_z(self):
        scan = make_scan(steps=(22, 22))
        frames = _planes(scan, (1.0, 2.0))
        loops = [_loop("scan_z", 2, 0.1), _loop("scan_y", 22, 0.035), _loop("scan_x", 22, 0.035)]
        result = MonalisaLatticeReconstructor().process(
            _recorded(frames, loops), _params(**PLAIN)
        )
        assert result.axis_labels == ["Z", "Y", "X"]
        assert result.data.shape[0] == 2
        assert result.axis_scales == pytest.approx([100.0, 35.0, 35.0])
        ratio = _interior(result.data[1]) / _interior(result.data[0])
        assert np.median(ratio) == pytest.approx(2.0, rel=0.02)
        layers = {layer.component: layer for layer in result.display_layers()}
        assert layers["background"].axis_labels == ["Z", "Y", "X"]

    def test_timepoints_and_planes(self):
        scan = make_scan(steps=(11, 11), background=0.0)
        frames = _planes(scan, (1.0, 2.0, 3.0, 4.0))
        loops = [
            _loop("time", 2), _loop("scan_z", 2, 0.1),
            _loop("scan_y", 11, 0.035), _loop("scan_x", 11, 0.035),
        ]
        result = MonalisaLatticeReconstructor().process(
            _recorded(frames, loops), _params(**PLAIN)
        )
        assert result.axis_labels == ["T", "Z", "Y", "X"]
        assert result.data.shape[:2] == (2, 2)
        assert result.axis_scales[:2] == pytest.approx([1.0, 100.0])
        expected = {(0, 0): 1.0, (0, 1): 2.0, (1, 0): 3.0, (1, 1): 4.0}
        for (t, z), factor in expected.items():
            ratio = _interior(result.data[t, z]) / _interior(result.data[0, 0])
            assert np.median(ratio) == pytest.approx(factor, rel=0.02)

    def test_fast_execution_matches_full_extraction_and_batches_recording(
        self, monkeypatch
    ):
        """Unified Fast restores the mature Fast execution contract only.

        The joint estimator and placed result stay identical; the recording
        is extracted through the no-noise path once instead of once per T/Z
        stack, and resolved Fast calibration must not scan every stack for a
        representative modulation image.
        """
        from imswitch.improcess.reconstructors.monalisa.calibration import (
            PatternLocalization,
        )
        from imswitch.improcess.reconstructors.monalisa.extraction import (
            ExtractionOperator,
        )
        import imswitch.improcess.reconstructors.monalisa_lattice.reconstructor as module

        scan = make_scan(steps=(11, 11), background=20.0)
        frames = _planes(scan, (1.0, 1.1, 0.9, 1.2))
        loops = [
            _loop("time", 2), _loop("scan_z", 2, 0.1),
            _loop("scan_y", 11, 0.07), _loop("scan_x", 11, 0.07),
        ]
        localization = PatternLocalization.manual_grid(11.0, 11.0, 4.2, 5.7)
        common = _params(
            **PLAIN,
            background="constant",
            variance_weighting=False,
            sharpen=False,
            spot_sigma_px=2.0,
            localization_refinement="fast",
            _pattern_localization=localization.to_dict(),
        )

        reference = MonalisaLatticeReconstructor().process(
            _recorded(frames, loops), {**common, "_fast_execution": False}
        )

        calls = []
        original = ExtractionOperator.apply_fast_device

        def counted(self, chunk, device="CPU", **kwargs):
            calls.append(int(np.asarray(chunk).shape[0]))
            return original(self, chunk, device, **kwargs)

        monkeypatch.setattr(ExtractionOperator, "apply_fast_device", counted)
        monkeypatch.setattr(
            module,
            "modulation_score",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("resolved Fast calibration must not rank T/Z stacks")
            ),
        )
        fast = MonalisaLatticeReconstructor().process(
            _recorded(frames, loops), {**common, "_fast_execution": True}
        )

        np.testing.assert_allclose(fast.data, reference.data, rtol=1e-6, atol=1e-6)
        np.testing.assert_allclose(
            fast.background, reference.background, rtol=1e-6, atol=1e-6
        )
        assert sum(calls) == frames.shape[0]
        assert len(calls) == 1  # this synthetic recording is well below 256 MiB
        assert fast.diagnostics["fast execution"] == "batched amplitude-only extraction"

    @pytest.mark.parametrize("source_kind", ("layout", "raster"))
    @pytest.mark.parametrize("orientation, rank_expected", (
        ("+x+y", False), ("auto", True),
    ))
    def test_resolved_fast_stack_ranking_only_for_auto_orientation(
        self, monkeypatch, source_kind, orientation, rank_expected
    ):
        """Explicit orientation should never rank already-extracted T/Z stacks.

        Auto orientation must still select the best-modulated stack. Both
        recorded-layout and conventional raster Fast paths obey this rule.
        """
        from imswitch.improcess.reconstructors.monalisa.calibration import (
            PatternLocalization,
        )
        import imswitch.improcess.reconstructors.monalisa_lattice.reconstructor as module

        scan = make_scan(steps=(11, 11), background=20.0)
        frames = _planes(scan, (1.0, 1.2, 0.8))
        if source_kind == "layout":
            source = _recorded(frames, [
                _loop("scan_z", 3, 0.1),
                _loop("scan_y", 11, 0.07), _loop("scan_x", 11, 0.07),
            ])
            rank_name = "_fast_stack_order"
        else:
            source = _recording(frames)
            rank_name = "_fast_contiguous_stack_order"

        rank = getattr(module, rank_name)
        calls = []

        def record_ranking(*args, **kwargs):
            calls.append(True)
            return rank(*args, **kwargs)

        monkeypatch.setattr(module, rank_name, record_ranking)
        params = _params(
            **PLAIN,
            orientation=orientation,
            background="constant",
            variance_weighting=False,
            sharpen=False,
            spot_sigma_px=2.0,
            localization_refinement="fast",
            _pattern_localization=PatternLocalization.manual_grid(
                11.0, 11.0, 4.2, 5.7
            ).to_dict(),
            _fast_execution=True,
        )
        if source_kind == "raster":
            params.update(scan_steps_fast=11, scan_steps_slow=11, scan_step_nm=70)
        result = MonalisaLatticeReconstructor().process(source, params)
        assert len(calls) == int(rank_expected)
        if source_kind == "layout":
            assert ("orientation stack" in result.diagnostics) is rank_expected
        if not rank_expected:
            assert result.diagnostics["resolved_orientation"] == "+x+y"

    def test_locked_fast_yz_volume_skips_stack_ranking(self, monkeypatch):
        """The user-facing YZ case: fixed orientation, multiple Z planes."""
        from imswitch.improcess.reconstructors.monalisa.calibration import (
            PatternLocalization,
        )
        import imswitch.improcess.reconstructors.monalisa_lattice.reconstructor as module

        def ranking_not_needed(*_args, **_kwargs):
            raise AssertionError("locked orientation must not rank Z planes")

        monkeypatch.setattr(module, "_fast_stack_order", ranking_not_needed)
        line = make_scan(steps=(1, 11), background=20.0)
        frames = _planes(line, (1.0, 1.2, 0.8))
        result = MonalisaLatticeReconstructor().process(
            _recorded(frames, [
                _loop("scan_z", 3, 0.1), _loop("scan_y", 11, 0.07),
            ]),
            _params(
                **PLAIN,
                orientation="+x+y",
                background="constant",
                variance_weighting=False,
                sharpen=False,
                spot_sigma_px=2.0,
                localization_refinement="fast",
                _pattern_localization=PatternLocalization.manual_grid(
                    11.0, 11.0, 4.2, 5.7
                ).to_dict(),
                _fast_execution=True,
            ),
        )
        assert result.axis_labels == ["Z", "Y", "X"]
        assert result.data.shape[0] == 3
        assert result.diagnostics["resolved_orientation"] == "+x+y"
        assert "orientation stack" not in result.diagnostics

    def test_the_pinhole_stack_follows_the_planes(self):
        wide = make_physical_scan(cells=10, sigma_e=1.2, sigma_d=1.5, seed=3)
        frames = _planes(wide, (1.0, 1.0))
        steps = int(np.sqrt(wide.frames.shape[0]))
        loops = [_loop("scan_z", 2, 0.1), _loop("scan_y", steps, 0.03), _loop("scan_x", steps, 0.03)]
        result = MonalisaLatticeReconstructor().process(
            _recorded(frames, loops), _params(pinhole_stack=True)
        )
        assert result.axis_labels == ["Z", "Y", "X"]
        assert result.pinholes.shape == (2, result.pinholes.shape[1], *result.data.shape[1:])
        assert result.diagnostics["image"] == "reassigned"
        layers = {layer.component: layer for layer in result.display_layers()}
        assert layers["pinholes"].axis_labels == ["Z", "Pinhole", "Y", "X"]

    def test_recorded_steps_of_different_sizes_cover_the_cell(self):
        """22 x 11 steps of 35 and 70 nm, pixel size unknown: the ratio of
        the recorded steps is known even when their size in pixels is not."""
        scan = make_scan(steps=(22, 11), step=np.diag([0.5, 1.0]))
        loops = [_loop("scan_y", 11, 0.07), _loop("scan_x", 22, 0.035)]
        result = MonalisaLatticeReconstructor().process(
            _recorded(scan.frames, loops), _params(**PLAIN)
        )
        assert result.diagnostics["coverage of the cell"].startswith("0 holes, 0 overlaps of 242")
        assert result.axis_scales == pytest.approx([70.0, 35.0])
        assert result.diagnostics["camera pixel (nm)"] == pytest.approx(70.0, abs=0.5)

    def test_the_panels_step_outranks_the_layouts(self):
        scan = make_scan(steps=(22, 22))
        loops = [_loop("scan_y", 22, 0.035), _loop("scan_x", 22, 0.035)]
        result = MonalisaLatticeReconstructor().process(
            _recorded(scan.frames, loops), _params(scan_step_nm=70.0, **PLAIN)
        )
        assert result.axis_scales == pytest.approx([70.0, 70.0])
        assert result.output_pixel_size_nm == pytest.approx(70.0)
        assert "step from the panel" in result.diagnostics["scan"]
        assert result.diagnostics["camera pixel (nm)"] == pytest.approx(140.0, abs=1.0)

    def test_an_empty_plane_does_not_fail_the_volume(self):
        line = make_scan(steps=(1, 22), background=0.0)
        frames = _planes(line, (1.0, 0.0, 2.0))
        loops = [_loop("scan_z", 3, 0.1), _loop("scan_y", 22, 0.035)]
        result = MonalisaLatticeReconstructor().process(
            _recorded(frames, loops), _params()          # frame gain on
        )
        assert result.data.shape[0] == 3
        assert np.all(np.isfinite(result.data))
        assert np.abs(result.data[1]).max() < 1e-6
        assert "frame gain (% rms)" in result.diagnostics

    def test_matching_manual_counts_keep_the_acquisition_layout(self):
        scan = make_scan(steps=(22, 22))
        loops = [_loop("scan_y", 22, 0.035), _loop("scan_x", 22, 0.035)]
        result = MonalisaLatticeReconstructor().process(
            _recorded(scan.frames, loops),
            _params(scan_steps_fast=22, scan_steps_slow=22, **PLAIN),
        )
        assert "acquisition layout" in result.diagnostics["scan"]
        assert "frames placed by" in result.diagnostics

    def test_independent_xy_step_overrides_outweigh_layout_metadata(self):
        scan = make_scan(steps=(22, 11), step=np.diag([0.5, 1.0]))
        loops = [_loop("scan_y", 11, 0.08), _loop("scan_x", 22, 0.04)]
        result = MonalisaLatticeReconstructor().process(
            _recorded(scan.frames, loops),
            _params(scan_step_x_nm=35.0, scan_step_y_nm=70.0,
                    orientation="+x+y", **PLAIN),
        )
        assert result.axis_scales == pytest.approx([70.0, 35.0])
        assert "step from the panel" in result.diagnostics["scan"]

    def test_yz_scan_z_step_override_preserves_plane_count(self):
        line = make_scan(steps=(1, 22), background=0.0)
        frames = _planes(line, (1.0, 1.0, 1.0))
        loops = [_loop("scan_z", 3, 0.1), _loop("scan_y", 22, 0.035)]
        result = MonalisaLatticeReconstructor().process(
            _recorded(frames, loops),
            _params(scan_step_y_nm=40.0, scan_step_z_nm=150.0,
                    orientation="+x+y", **PLAIN),
        )
        assert result.axis_labels == ["Z", "Y", "X"]
        assert result.data.shape[0] == 3
        assert result.axis_scales[0] == pytest.approx(150.0)
        assert result.axis_scales[1] == pytest.approx(40.0)

    def test_manual_xy_counts_do_not_drop_recorded_z(self):
        line = make_scan(steps=(1, 22), background=0.0)
        loops = [_loop("scan_z", 2, 0.1), _loop("scan_y", 22, 0.035)]
        result = MonalisaLatticeReconstructor().process(
            _recorded(_planes(line, (1.0, 1.0)), loops),
            _params(scan_steps_x=1, scan_steps_y=22,
                    orientation="+x+y", **PLAIN),
        )
        assert result.axis_labels == ["Z", "Y", "X"]
        assert result.data.shape[0] == 2

    def test_independent_xy_steps_without_layout_use_the_step_ratio(self):
        scan = make_scan(steps=(22, 11), step=np.diag([0.5, 1.0]))
        result = MonalisaLatticeReconstructor().process(
            _recording(scan.frames),
            _params(scan_steps_fast=22, scan_steps_slow=11,
                    scan_step_x_nm=35.0, scan_step_y_nm=70.0,
                    orientation="+x+y", **PLAIN),
        )
        assert result.axis_scales == pytest.approx([70.0, 35.0], rel=0.01)

    def test_manual_xyz_without_layout_reconstructs_z_volume(self):
        scan = make_scan(steps=(11, 11), background=0.0)
        result = MonalisaLatticeReconstructor().process(
            _recording(_planes(scan, (1.0, 1.0, 1.0)), _attrs()),
            _params(scan_steps_x=11, scan_steps_y=11,
                    scan_steps_z=3, scan_step_z_nm=120.0, **PLAIN),
        )
        assert result.axis_labels == ["Z", "Y", "X"]
        assert result.data.shape[0] == 3
        assert result.axis_scales[0] == pytest.approx(120.0)

    def test_a_pixel_size_needs_a_recorded_step(self):
        line = make_scan(steps=(1, 22))
        loops = [_loop("scan_z", 1), _loop("scan_y", 22)]
        with pytest.raises(ValueError, match="pixel size"):
            MonalisaLatticeReconstructor().process(
                _recorded(line.frames, loops), _params(pixel_size_nm=70.0, **PLAIN)
            )

    def test_two_colours_interleaved_per_line_make_a_c_axis(self):
        """Two conditions (colours) recorded line by line: the frames of a
        line are [line/A][line/B]; each condition is a scan of its own."""
        scan = make_scan(steps=(11, 11), background=0.0)
        lines = scan.frames.reshape(11, 11, *scan.frames.shape[1:])
        interleaved = np.concatenate(
            [np.stack([line, 2.0 * line]) for line in lines]
        ).reshape(-1, *scan.frames.shape[1:])
        loops = [
            _loop("scan_y", 11, 0.035), _loop("condition", 2, labels=("green", "red")),
            _loop("scan_x", 11, 0.035),
        ]
        result = MonalisaLatticeReconstructor().process(
            _recorded(interleaved, loops), _params(**PLAIN)
        )
        assert result.axis_labels == ["C", "Y", "X"]
        assert result.condition_labels == ("green", "red")
        assert "2 conditions (green, red)" in result.diagnostics["scan"]
        ratio = _interior(result.data[1]) / _interior(result.data[0])
        assert np.median(ratio) == pytest.approx(2.0, rel=0.02)
        alone = MonalisaLatticeReconstructor().process(
            _recorded(scan.frames, [_loop("scan_y", 11, 0.035), _loop("scan_x", 11, 0.035)]),
            _params(**PLAIN),
        )
        # The spot is calibrated on the mean of both colours, so the match
        # with a solo run is close, not exact.
        np.testing.assert_allclose(result.data[0], alone.data, rtol=1e-3, atol=1e-3)

    def test_two_colours_one_image_each_make_a_c_axis(self):
        scan = make_scan(steps=(11, 11), background=0.0)
        loops = [
            _loop("condition", 2, labels=("green", "red")),
            _loop("scan_y", 11, 0.035), _loop("scan_x", 11, 0.035),
        ]
        result = MonalisaLatticeReconstructor().process(
            _recorded(_planes(scan, (1.0, 2.0)), loops), _params(**PLAIN)
        )
        assert result.axis_labels == ["C", "Y", "X"]
        ratio = _interior(result.data[1]) / _interior(result.data[0])
        assert np.median(ratio) == pytest.approx(2.0, rel=0.02)

    def test_a_good_recording_can_supply_localization_to_bad_timepoints(self):
        scan = make_scan(steps=(11, 11), background=0.0)
        loops = [_loop("scan_y", 11, 0.035), _loop("scan_x", 11, 0.035)]
        good = _recorded(scan.frames, loops, name="good")
        bad_frames = np.zeros_like(scan.frames)
        bad = _recorded(bad_frames, loops, name="bad")

        # The bad timepoint cannot localize by itself.
        with pytest.raises(ValueError, match="periodic|peaks|lattice"):
            MonalisaLatticeReconstructor().process(bad, _params(**PLAIN))

        plugin = MonalisaLatticeReconstructor()
        reference = plugin.process(good, _params(**PLAIN))
        assert reference.diagnostics["localization"] == "from this recording (good)"

        reused = plugin.process(
            bad, _params(reuse_localization=True, **PLAIN)
        )
        assert reused.diagnostics["localization"] == "reused from good"
        assert reused.data.shape == reference.data.shape
        assert np.all(np.isfinite(reused.data))
        assert np.max(np.abs(reused.data)) < 1e-6

    def test_reuse_requires_a_cached_reference(self):
        scan = make_scan(steps=(11, 11))
        loops = [_loop("scan_y", 11, 0.035), _loop("scan_x", 11, 0.035)]
        with pytest.raises(ValueError, match="Reconstruct one good recording first"):
            MonalisaLatticeReconstructor().process(
                _recorded(scan.frames, loops),
                _params(reuse_localization=True, **PLAIN),
            )

    def test_results_of_several_recordings_consolidate_along_time(self):
        """A lapse recorded one file per timepoint, reconstructed file by file."""
        scan = make_scan(steps=(11, 11), background=0.0)
        loops = [_loop("scan_y", 11, 0.035), _loop("scan_x", 11, 0.035)]
        plugin = MonalisaLatticeReconstructor()
        assert plugin.supports_consolidation
        first = plugin.process(_recorded(scan.frames, loops, name="t0"), _params(**PLAIN))
        second = plugin.process(
            _recorded(2.0 * scan.frames, loops, name="t1"), _params(**PLAIN)
        )
        lapse = plugin.consolidate([first, second])
        assert lapse.axis_labels == ["T", "Y", "X"]
        assert lapse.data.shape == (2, *first.data.shape)
        assert lapse.axis_scales == pytest.approx([1.0, 35.0, 35.0])
        np.testing.assert_array_equal(lapse.data[0], first.data)
        assert "2 results" in lapse.diagnostics["consolidated"]
        assert plugin.consolidate([first]) is first
        with pytest.raises(ValueError, match="does not match"):
            plugin.consolidate([first, plugin.process(
                _recorded(make_scan(steps=(22, 22)).frames,
                          [_loop("scan_y", 22, 0.035), _loop("scan_x", 22, 0.035)]),
                _params(**PLAIN),
            )])

    def test_the_panel_describes_the_layout(self, qapp):
        widget = MonalisaLatticeReconstructor().make_param_widget(QtWidgets.QWidget())
        recording = _recorded(
            np.zeros((66, 4, 4)), [_loop("scan_z", 3, 0.1), _loop("scan_y", 22, 0.035)]
        )
        widget.load_from_attrs({}, recording)
        text = widget.p.param("Recording").value()
        assert "y: 22 steps of 35 nm" in text and "3 Z planes of 100 nm" in text
        widget.setOutputPixelSize((35.0, 770.0))
        assert widget.p.param("Output pixel").value() == "Y 0.035 / X 0.77 µm"


class TestFailures:
    def test_frames_of_the_wrong_rank(self):
        with pytest.raises(ValueError, match="frames, rows, cols"):
            MonalisaLatticeReconstructor().process(
                _recording(np.zeros((4, 4))), _params()
            )

    def test_a_pixel_size_needs_a_step(self):
        scan = make_scan()
        with pytest.raises(ValueError, match="step"):
            MonalisaLatticeReconstructor().process(
                _recording(scan.frames), _params(pixel_size_nm=77.0)
            )

    def test_frames_without_a_pattern(self):
        rng = np.random.default_rng(0)
        with pytest.raises(ValueError, match="periodic|peaks"):
            MonalisaLatticeReconstructor().process(
                _recording(rng.poisson(100.0, (484, 64, 64)).astype(float)), _params()
            )

    def test_progress_is_reported(self):
        seen = []
        context = ReconstructionContext(progress_callback=seen.append)
        MonalisaLatticeReconstructor().process(
            _recording(make_scan().frames), _params(**PLAIN), context=context
        )
        assert [update.phase for update in seen][0] == "inspect"
        assert seen[-1].phase == "finalize"
        fractions = [update.fraction for update in seen]
        assert fractions == sorted(fractions)


class TestReusedLocalization:
    """A reused localization is the reference's lattice on this scan."""

    def test_a_raster_reuse_takes_its_step_from_its_own_scan(self):
        # The reference covers the cell in 11 steps, the reused scan in 9:
        # the step and the raster are the reused scan's, as if localized.
        reference = make_scan(steps=(11, 11), background=0.0)
        other = make_scan(steps=(9, 9), background=0.0)
        plugin = MonalisaLatticeReconstructor()
        plugin.process(
            _recording(reference.frames, name="reference"),
            _params(scan_steps_fast=11, scan_steps_slow=11, **PLAIN),
        )
        params = _params(scan_steps_fast=9, scan_steps_slow=9, **PLAIN)
        fresh = MonalisaLatticeReconstructor().process(
            _recording(other.frames, name="other"), params
        )
        reused = plugin.process(
            _recording(other.frames, name="other"),
            {**params, "reuse_localization": True},
        )
        assert reused.diagnostics["localization"] == "reused from reference"
        assert reused.data.shape == fresh.data.shape
        inner = (slice(20, -20), slice(20, -20))
        assert np.allclose(
            reused.data[inner], fresh.data[inner],
            rtol=0.02, atol=0.02 * float(np.max(fresh.data[inner])),
        )

    def test_the_settings_of_the_extraction_are_the_references(self):
        scan = make_scan(steps=(11, 11), background=0.0)
        params = _params(scan_steps_fast=11, scan_steps_slow=11, **PLAIN)
        plugin = MonalisaLatticeReconstructor()
        plugin.process(_recording(scan.frames, name="good"), params)
        same = plugin.process(
            _recording(scan.frames, name="again"),
            {**params, "reuse_localization": True},
        )
        assert "localization_settings" not in same.diagnostics
        changed = plugin.process(
            _recording(scan.frames, name="again"),
            {**params, "reuse_localization": True, "background": "none"},
        )
        assert changed.diagnostics["localization_settings"] == (
            "background kept from good"
        )

    def test_a_run_that_did_not_finish_is_not_cached(self):
        scan = make_scan(steps=(11, 11), background=0.0)
        params = _params(scan_steps_fast=11, scan_steps_slow=11, **PLAIN)
        plugin = MonalisaLatticeReconstructor()
        plugin.process(_recording(scan.frames, name="good"), params)

        # Three scans; cancelled once the second has started, before the third.
        token = CancellationToken()

        def progress(update):
            if update.phase == "assemble" and update.completed == 1:
                token.cancel()

        context = ReconstructionContext(
            progress_callback=progress, cancellation_token=token
        )
        frames = np.concatenate([scan.frames] * 3)
        with pytest.raises(ReconstructionCancelled):
            plugin.process(_recording(frames, name="cancelled"), params, context=context)

        reused = plugin.process(
            _recording(scan.frames, name="later"),
            {**params, "reuse_localization": True},
        )
        assert reused.diagnostics["localization"] == "reused from good"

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


def test_lattice_volume_exposes_orthogonal_views_and_yz_default():
    result = MonalisaLatticeResult(
        name="yz",
        image=np.zeros((3, 4, 5), dtype=np.float32),
        output_pixel_nm=(35.0, 35.0),
        params={},
        diagnostics={},
        axis_labels=["Z", "Y", "X"],
        plane_step_nm=100.0,
        scanned_axes=("y", "z"),
    )

    assert [mode.name for mode in result.view_modes] == ["Standard", "Bottom", "Left"]
    assert result.initial_view_mode_name() == "Left"
