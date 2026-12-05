"""The Segmentation panel's preview, driven against a real napari viewer model.

The other preview tests use a fake viewer whose layer list has no events, so
they could not see this: napari makes a freshly added layer the active one,
the panel listens for active-layer changes to drop a stale preview, and so
pressing Preview removed the very layer it had just added. The summary still
read as if a preview were on screen.

Each test runs twice: with the panel computing its preview inline (no
controller), and with a ``ResultProcessorController`` computing it on a worker
thread, where the layer is added when the result comes back.
"""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("napari")
from napari.components import ViewerModel  # noqa: E402

from imswitch.improcess.controller.ResultProcessorController import (  # noqa: E402
    ResultProcessorController,
)
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.view.SegmentationWidget import SegmentationWidget  # noqa: E402

LABELS_PREVIEW = SegmentationWidget._preview_layer_name
MASK_PREVIEW = SegmentationWidget._binary_preview_layer_name
SPOT_VALUE = 100.0


def _two_spots(shape=(64, 64)):
    image = np.zeros(shape, dtype=np.float32)
    image[..., 8:20, 8:20] = SPOT_VALUE
    image[..., 36:56, 30:50] = SPOT_VALUE
    return image


def _names(viewer):
    return [layer.name for layer in viewer.layers]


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


#: Generous: a preview of a 64 x 64 frame takes milliseconds.
PREVIEW_TIMEOUT_MS = 10000


def _make_panel(qtbot, viewer, mode):
    widget = SegmentationWidget(viewer)
    qtbot.addWidget(widget)
    controller = None
    if mode == "background":
        controller = ResultProcessorController(
            commChannel=_Comm(), widget=widget, factory=None, moduleCommChannel=None
        )
    return widget, controller


def _preview(qtbot, widget):
    """Press Preview and wait for its answer (immediate when inline)."""
    widget.previewButton.click()
    qtbot.waitUntil(lambda: not widget.isPreviewPending(), timeout=PREVIEW_TIMEOUT_MS)


@pytest.fixture(params=["inline", "background"])
def panel(qtbot, request):
    viewer = ViewerModel()
    viewer.add_image(_two_spots(), name="spots")
    widget, controller = _make_panel(qtbot, viewer, request.param)
    yield viewer, widget
    if controller is not None:
        assert controller.shutdown(3000)


def test_preview_layer_stays_in_the_viewer(qtbot, panel):
    viewer, widget = panel
    _preview(qtbot, widget)
    assert LABELS_PREVIEW in _names(viewer)
    labels = viewer.layers[LABELS_PREVIEW].data
    assert int(labels.max()) == 2
    assert "Preview: 2 region(s)" in widget.summaryLabel.text()


def test_preview_keeps_the_source_layer_active(qtbot, panel):
    viewer, widget = panel
    _preview(qtbot, widget)
    assert viewer.layers.selection.active.name == "spots"


def test_mask_preview_layer_stays_in_the_viewer(qtbot, panel):
    viewer, widget = panel
    widget.previewModeCombo.setCurrentIndex(1)
    _preview(qtbot, widget)
    assert MASK_PREVIEW in _names(viewer)
    assert LABELS_PREVIEW not in _names(viewer)


def test_a_second_preview_updates_the_same_layer(qtbot, panel):
    viewer, widget = panel
    _preview(qtbot, widget)
    _preview(qtbot, widget)
    assert _names(viewer).count(LABELS_PREVIEW) == 1


def test_selecting_another_layer_still_drops_the_preview(qtbot, panel):
    viewer, widget = panel
    _preview(qtbot, widget)
    other = viewer.add_image(_two_spots(), name="other")
    viewer.layers.selection.active = other
    assert LABELS_PREVIEW not in _names(viewer)
    assert MASK_PREVIEW not in _names(viewer)


@pytest.mark.parametrize("mode", ["inline", "background"])
def test_preview_of_one_plane_of_a_stack(qtbot, mode):
    viewer = ViewerModel()
    viewer.add_image(_two_spots((3, 64, 64)), name="stack")
    widget, controller = _make_panel(qtbot, viewer, mode)
    try:
        _preview(qtbot, widget)
        assert LABELS_PREVIEW in _names(viewer)
        # Moving to another plane makes the preview describe the wrong image.
        viewer.dims.set_current_step(0, 2)
        assert LABELS_PREVIEW not in _names(viewer)
    finally:
        if controller is not None:
            assert controller.shutdown(3000)


def test_segment_publishes_through_the_controller(qtbot):
    viewer = ViewerModel()
    viewer.add_image(_two_spots(), name="spots")
    widget = SegmentationWidget(viewer)
    qtbot.addWidget(widget)
    comm = _Comm()
    controller = ResultProcessorController(
        commChannel=comm, widget=widget, factory=None, moduleCommChannel=None
    )
    try:
        result = ArrayProcessingResult("spots", _two_spots(), ["Y", "X"])
        comm.sigCurrentResultChanged.emit(result)
        _preview(qtbot, widget)
        assert LABELS_PREVIEW in _names(viewer)
        assert widget.runButton.isEnabled()
        widget.runButton.click()
        qtbot.waitUntil(lambda: len(comm.produced) == 1, timeout=10000)
        produced = comm.produced[0]
        assert int(np.asarray(produced.analysis.labels).max()) == 2
        # The published result becomes the panel's current one, and the
        # region actions work from it.
        qtbot.waitUntil(lambda: not widget.isRunning(), timeout=10000)
        assert widget._last_analysis is produced.analysis
    finally:
        controller.shutdown(3000)
