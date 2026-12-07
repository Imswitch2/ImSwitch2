"""Preview in the generic processor panel: one plane, in the background, never a result.

Real panel, napari's ``ViewerModel``, and where it matters the real controller
and its worker thread. A computation is held on a ``threading.Event`` where a
test needs it to be still running; nothing here waits on a sleep.
"""

import importlib.util
import os
import threading
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("napari")
from napari.components import ViewerModel  # noqa: E402

from imswitch.improcess.analysis.preview_plane import can_preview  # noqa: E402
from imswitch.improcess.controller.ResultProcessorController import (  # noqa: E402
    ResultProcessorController,
)
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.provenance import graph_of  # noqa: E402
from imswitch.improcess.processors.background.processor import SubtractBackgroundProcessor  # noqa: E402
from imswitch.improcess.processors.base import Processor  # noqa: E402
from imswitch.improcess.processors.deconvolution.processor import RichardsonLucyProcessor  # noqa: E402
from imswitch.improcess.processors.execution import execute_preview, execute_run  # noqa: E402
from imswitch.improcess.processors.filters.processor import FilterProcessor  # noqa: E402
from imswitch.improcess.processors.projection.processor import ProjectionProcessor  # noqa: E402
from imswitch.improcess.processors.run import run_processor  # noqa: E402
from imswitch.improcess.processors.threshold.processor import ThresholdProcessor  # noqa: E402
from imswitch.improcess.view.preview_controls import (  # noqa: E402
    COMPUTING_PREVIEW_TEXT,
    LIVE_PREVIEW_DELAY_MS,
    VIEW_CHANGED_TEXT,
)
from imswitch.improcess.view.ResultProcessorWidget import ResultProcessorWidget  # noqa: E402

TIMEOUT_MS = 20000
HOLD_LIMIT_S = 20
DOCK_WIDTH_PX = 340
PLANES = 3
SHOWN_PLANE = 1
EXAMPLES = Path(__file__).resolve().parents[3] / "examples" / "improcess_plugins"


def _stack(labels=("Z", "Y", "X"), shape=(PLANES, 40, 48), seed=1):
    rng = np.random.default_rng(seed)
    data = rng.poisson(50.0, size=shape).astype(np.float32)
    # A bright square per plane, at a different place, so planes differ.
    for plane in range(shape[0]):
        data[plane, 8 + 4 * plane:20 + 4 * plane, 10:24] += 400.0
    return ArrayProcessingResult("stack", data, list(labels), axis_scales=[1.0, 0.1, 0.1], scale_unit="um")


def _viewer_showing(result, plane=SHOWN_PLANE):
    viewer = ViewerModel()
    viewer.add_image(
        np.asarray(result.data), name=result.name,
        metadata={"result_uid": result.result_uid, "plane_axes": tuple(result.axis_labels[-2:])},
    )
    viewer.dims.set_current_step(0, plane)
    return viewer


class _Signal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            slot(*args)


class _Comm:
    def __init__(self):
        self.sigCurrentResultChanged = _Signal()
        self.sigResultsChanged = _Signal()
        self.sigResultProduced = _Signal()
        self.produced = []
        self.sigResultProduced.connect(lambda result, name: self.produced.append(result))

    def getAllResults(self):
        return []

    def getSelectedResults(self):
        return []


def _panel(qtbot, processor, result, viewer, *, controller=False):
    widget = ResultProcessorWidget(processor, napariViewer=viewer)
    qtbot.addWidget(widget)
    widget.setCurrentResult(result)
    comm = ctrl = None
    if controller:
        comm = _Comm()
        ctrl = ResultProcessorController(commChannel=comm, widget=widget, factory=None, moduleCommChannel=None)
    return widget, ctrl, comm


def _wait_preview(qtbot, widget):
    qtbot.waitUntil(lambda: not widget.isPreviewPending(), timeout=TIMEOUT_MS)


def _names(viewer):
    return [layer.name for layer in viewer.layers]


# -- which processors offer it ----------------------------------------------


OPTED_IN = [
    (FilterProcessor, {"method": "gaussian", "radius": 2.0, "amount": 0.6}),
    (FilterProcessor, {"method": "median", "radius": 1.0, "amount": 0.6}),
    (FilterProcessor, {"method": "unsharp", "radius": 1.5, "amount": 0.6}),
    (ThresholdProcessor, {"method": "otsu", "value": 0.0, "min_area": 4, "invert": False}),
    (SubtractBackgroundProcessor, {"radius": 10.0, "output_background": False}),
    (RichardsonLucyProcessor, {
        "iterations": 3, "psf_model": "gaussian", "wavelength_nm": 520.0, "na": 1.0,
        "fwhm_nm": 300.0, "pixel_size_nm": 0.0,
    }),
]


def test_the_opted_in_processors_offer_a_preview_and_others_do_not():
    for cls in (FilterProcessor, ThresholdProcessor, SubtractBackgroundProcessor, RichardsonLucyProcessor):
        assert can_preview(cls())[0], cls.__name__
    assert not can_preview(ProjectionProcessor())[0]


class _GridChanging(Processor):
    id = "test.grid-changing"
    name = "Grid changing"
    supports_preview = True          # asked for, but the output is on another grid
    preserves_grid = False

    @property
    def applies_to(self):
        return lambda result: True

    def make_param_widget(self, parent):
        from qtpy import QtWidgets

        return QtWidgets.QWidget(parent)

    def apply(self, result, params):
        return result


def test_a_preview_needs_a_kept_grid(qtbot):
    ok, reason = can_preview(_GridChanging())
    assert not ok and "pixel grid" in reason
    widget = ResultProcessorWidget(_GridChanging())
    qtbot.addWidget(widget)
    assert widget.previewButton is None and not widget.supportsPreview()


@pytest.mark.parametrize("cls, params", OPTED_IN, ids=lambda value: getattr(value, "id", ""))
def test_a_preview_has_the_numbers_a_full_run_gives_for_that_plane(qtbot, cls, params):
    import logging

    result = _stack()
    viewer = _viewer_showing(result)
    widget, _ctrl, _comm = _panel(qtbot, cls(), result, viewer)
    widget.parameterValues = lambda: dict(params)
    widget.preview()
    layer = widget.previewLayer()
    assert layer is not None and layer.name == f"Preview: {cls.name}"
    full, failures = run_processor(cls(), [result], dict(params), logging.getLogger(__name__))
    assert not failures
    expected = np.asarray(full[0].data)[SHOWN_PLANE]
    np.testing.assert_allclose(np.asarray(layer.data), expected, rtol=1e-5, atol=1e-5)
    assert np.asarray(layer.data).shape == np.asarray(result.data).shape[1:]
    if cls is ThresholdProcessor:
        assert type(layer).__name__ == "Labels" and 0 < layer.opacity < 1
    else:
        assert type(layer).__name__ == "Image"


def test_multichannel_data_previews_the_channel_on_screen(qtbot):
    import logging

    result = _stack(labels=("C", "Y", "X"))
    viewer = _viewer_showing(result, plane=2)
    widget, _ctrl, _comm = _panel(qtbot, FilterProcessor(), result, viewer)
    widget.preview()
    params = widget.parameterValues()
    full, _failures = run_processor(FilterProcessor(), [result], params, logging.getLogger(__name__))
    np.testing.assert_allclose(np.asarray(widget.previewLayer().data), np.asarray(full[0].data)[2], rtol=1e-6)
    assert "C 2" in widget.statusLabel.text()


def test_a_view_other_than_y_x_is_refused_with_a_reason(qtbot):
    result = _stack()
    viewer = ViewerModel()
    viewer.add_image(
        np.asarray(result.data), name=result.name,
        metadata={"result_uid": result.result_uid, "plane_axes": ("Z", "X")},
    )
    widget, _ctrl, _comm = _panel(qtbot, FilterProcessor(), result, viewer)
    widget.preview()
    assert widget.previewLayer() is None
    assert "Y-X view" in widget.statusLabel.text()


# -- the background, and what a preview must never do ----------------------


class _Recording(Processor):
    """A drop-in-style plugin: opts in with the one attribute, keeps state."""

    id = "test.recording-blur"
    name = "Recording blur"
    preserves_grid = True
    supports_preview = True
    threads: list = []
    gate = None
    started = None

    @classmethod
    def default_params(cls):
        return {"scale": 2.0}

    @property
    def applies_to(self):
        return lambda result: getattr(result.data, "ndim", 0) >= 2

    def make_param_widget(self, parent):
        from qtpy import QtWidgets

        widget = QtWidgets.QWidget(parent)
        layout = QtWidgets.QFormLayout(widget)
        spin = QtWidgets.QDoubleSpinBox()
        spin.setValue(2.0)
        layout.addRow("Scale", spin)
        widget.spin = spin
        widget.get_values = lambda: {"scale": float(spin.value())}
        return widget

    def apply(self, result, params):
        type(self).threads.append(threading.get_ident())
        if type(self).started is not None:
            type(self).started.set()
        if type(self).gate is not None:
            assert type(self).gate.wait(HOLD_LIMIT_S)
        self.last_params = params
        scale = float(params["scale"])
        params["scale"] = -1.0                      # a careless processor
        data = np.asarray(result.data) * scale
        return ArrayProcessingResult(f"{result.name} x{scale:g}", data, list(result.axis_labels))


@pytest.fixture
def recording():
    _Recording.threads = []
    _Recording.gate = None
    _Recording.started = None
    yield _Recording
    if _Recording.gate is not None:
        _Recording.gate.set()


def test_the_gui_thread_is_not_the_computing_thread(qtbot, recording):
    result = _stack()
    viewer = _viewer_showing(result)
    widget, ctrl, comm = _panel(qtbot, recording(), result, viewer, controller=True)
    try:
        widget.previewButton.click()
        assert widget.statusLabel.text() == COMPUTING_PREVIEW_TEXT
        _wait_preview(qtbot, widget)
        assert recording.threads and recording.threads[0] != threading.get_ident()
        np.testing.assert_allclose(widget.previewLayer().data, np.asarray(result.data)[SHOWN_PLANE] * 2.0)
    finally:
        assert ctrl.shutdown(3000)


def test_a_preview_never_reaches_the_results_or_the_provenance(qtbot, recording):
    import logging

    result = _stack()
    viewer = _viewer_showing(result)
    widget, ctrl, comm = _panel(qtbot, recording(), result, viewer, controller=True)
    graph_before = graph_of(result)
    try:
        widget.previewButton.click()
        _wait_preview(qtbot, widget)
        assert widget.previewLayer() is not None
        assert comm.produced == []
        assert graph_of(result) == graph_before
        # The panel's processor kept nothing, and the settings are untouched.
        assert not hasattr(widget.processor, "last_params")
        assert widget.parameterValues() == {"scale": 2.0}
    finally:
        assert ctrl.shutdown(3000)
    # What the preview path hands back carries no provenance; a run's does.
    plane = ArrayProcessingResult("plane", np.ones((4, 4), np.float32), ["Y", "X"])
    preview = execute_preview(recording(), [plane], {"scale": 2.0}, logging.getLogger(__name__))
    run = execute_run(recording(), [plane], {"scale": 2.0}, logging.getLogger(__name__))
    assert graph_of(preview.results[0]) is None
    assert graph_of(run.results[0]) is not None


def test_running_for_real_removes_the_preview(qtbot, recording):
    result = _stack()
    viewer = _viewer_showing(result)
    widget, ctrl, comm = _panel(qtbot, recording(), result, viewer, controller=True)
    try:
        widget.previewButton.click()
        _wait_preview(qtbot, widget)
        assert widget.previewLayer() is not None
        widget.runButton.click()
        assert widget.previewLayer() is None
        qtbot.waitUntil(lambda: len(comm.produced) == 1, timeout=TIMEOUT_MS)
        assert np.asarray(comm.produced[0].data).shape == np.asarray(result.data).shape
        assert f"Preview: {recording.name}" not in [getattr(r, "name", "") for r in comm.produced]
    finally:
        assert ctrl.shutdown(3000)


def test_a_new_plane_or_result_removes_the_preview(qtbot, recording):
    result = _stack()
    viewer = _viewer_showing(result)
    widget, _ctrl, _comm = _panel(qtbot, recording(), result, viewer)
    widget.preview()
    assert widget.previewLayer() is not None
    viewer.dims.set_current_step(0, 2)
    assert widget.previewLayer() is None
    assert widget.statusLabel.text() == VIEW_CHANGED_TEXT

    widget.preview()
    assert widget.previewLayer() is not None
    widget.setCurrentResult(_stack(seed=5))
    assert widget.previewLayer() is None

    widget.setCurrentResult(result)
    widget.preview()
    widget.previewClearButton.click()
    assert widget.previewLayer() is None and f"Preview: {recording.name}" not in _names(viewer)


def test_a_result_for_a_plane_no_longer_shown_is_dropped(qtbot, recording):
    recording.gate, recording.started = threading.Event(), threading.Event()
    result = _stack()
    viewer = _viewer_showing(result)
    widget, ctrl, _comm = _panel(qtbot, recording(), result, viewer, controller=True)
    try:
        widget.previewButton.click()
        assert recording.started.wait(HOLD_LIMIT_S)
        viewer.dims.set_current_step(0, 0)
        assert not widget.isPreviewPending()
        recording.gate.set()
        qtbot.waitUntil(lambda: not ctrl._previewRunner.isBusy(), timeout=TIMEOUT_MS)
        assert widget.previewLayer() is None
    finally:
        assert ctrl.shutdown(3000)


def test_live_is_off_by_default_and_follows_a_change(qtbot, recording):
    result = _stack()
    viewer = _viewer_showing(result)
    widget, ctrl, _comm = _panel(qtbot, recording(), result, viewer, controller=True)
    try:
        assert not widget.liveCheck.isChecked()
        widget.paramWidget.spin.setValue(3.0)              # Live off: nothing happens
        assert widget.previewLayer() is None and not widget.isPreviewPending()
        widget.liveCheck.setChecked(True)                  # previews at once
        _wait_preview(qtbot, widget)
        np.testing.assert_allclose(widget.previewLayer().data, np.asarray(result.data)[SHOWN_PLANE] * 3.0)
        widget.paramWidget.spin.setValue(4.0)
        qtbot.waitUntil(
            lambda: widget.previewLayer() is not None
            and np.allclose(widget.previewLayer().data, np.asarray(result.data)[SHOWN_PLANE] * 4.0),
            timeout=LIVE_PREVIEW_DELAY_MS * 20,
        )
        viewer.dims.set_current_step(0, 2)                 # the preview follows the plane
        qtbot.waitUntil(
            lambda: widget.previewLayer() is not None
            and np.allclose(widget.previewLayer().data, np.asarray(result.data)[2] * 4.0),
            timeout=LIVE_PREVIEW_DELAY_MS * 20,
        )
    finally:
        assert ctrl.shutdown(3000)


def test_the_example_plugin_opts_in_with_the_same_attribute(qtbot):
    spec = importlib.util.spec_from_file_location("gaussian_blur_example", EXAMPLES / "gaussian_blur.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    processor = module.GaussianBlurProcessor()
    assert can_preview(processor)[0]
    result = _stack()
    viewer = _viewer_showing(result)
    widget, _ctrl, _comm = _panel(qtbot, processor, result, viewer)
    widget.preview()
    from scipy.ndimage import gaussian_filter

    expected = gaussian_filter(np.asarray(result.data)[SHOWN_PLANE], sigma=2.0)
    np.testing.assert_allclose(widget.previewLayer().data, expected, rtol=1e-5)


# -- layout -----------------------------------------------------------------


def test_the_preview_row_fits_a_narrow_dock(qtbot):
    widget = ResultProcessorWidget(FilterProcessor())
    qtbot.addWidget(widget)
    assert widget.previewButton.text() == "Preview"
    assert widget.previewClearButton.text() == "Clear"
    assert widget.liveCheck.text() == "Live"
    assert widget.minimumSizeHint().width() <= DOCK_WIDTH_PX
    widget.resize(DOCK_WIDTH_PX, widget.sizeHint().height())
    widget.show()
    qtbot.waitExposed(widget)
    row_right = max(
        w.geometry().right() for w in (widget.previewButton, widget.previewClearButton, widget.liveCheck)
    )
    assert row_right <= widget.width()
