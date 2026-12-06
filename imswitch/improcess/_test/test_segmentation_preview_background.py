"""The Segmentation panel computes its preview off the GUI thread.

Real widget, real controller, real threads, napari's ``ViewerModel``. A
computation is held on a ``threading.Event`` where a test needs it to be
still running; nothing here waits on a sleep.
"""

import os
import threading

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("napari")
from napari.components import ViewerModel  # noqa: E402
from qtpy import QtCore  # noqa: E402

from imswitch.improcess.analysis.segmentation_preview import SegmentationPreview  # noqa: E402
from imswitch.improcess.controller.preview_runner import PreviewRunner  # noqa: E402
from imswitch.improcess.controller.ResultProcessorController import (  # noqa: E402
    ResultProcessorController,
)
from imswitch.improcess.view.preview_controls import (  # noqa: E402
    COMPUTING_PREVIEW_TEXT,
    VIEW_CHANGED_TEXT,
)
from imswitch.improcess.view.SegmentationWidget import SegmentationWidget  # noqa: E402

LABELS_PREVIEW = SegmentationWidget._preview_layer_name
SPOT_VALUE = 100.0
TIMEOUT_MS = 10000
#: How long a held computation may wait for the test to release it.
HOLD_LIMIT_S = 20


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


class _Hold:
    """Records which thread computed, and can keep a computation running."""

    def __init__(self):
        self.threads = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def hold(self):
        self.release.clear()

    def wrap(self, original):
        def apply(job, image, params):
            self.threads.append(threading.get_ident())
            self.started.set()
            assert self.release.wait(HOLD_LIMIT_S)
            return original(job, image, params)
        return apply


@pytest.fixture
def setup(qtbot, monkeypatch):
    hold = _Hold()
    monkeypatch.setattr(SegmentationPreview, "apply", hold.wrap(SegmentationPreview.apply))
    viewer = ViewerModel()
    viewer.add_image(_two_spots((3, 64, 64)), name="stack")
    widget = SegmentationWidget(viewer)
    qtbot.addWidget(widget)
    comm = _Comm()
    controller = ResultProcessorController(
        commChannel=comm, widget=widget, factory=None, moduleCommChannel=None
    )
    yield viewer, widget, controller, comm, hold
    hold.release.set()
    assert controller.shutdown(3000)


def _idle(controller):
    return not controller._previewRunner.isBusy()


def test_the_gui_thread_is_not_the_computing_thread(qtbot, setup):
    viewer, widget, controller, _comm, hold = setup
    widget.previewButton.click()
    qtbot.waitUntil(lambda: not widget.isPreviewPending(), timeout=TIMEOUT_MS)
    assert hold.threads and hold.threads[0] != threading.get_ident()
    assert int(viewer.layers[LABELS_PREVIEW].data.max()) == 2
    assert "Preview: 2 region(s)" in widget.summaryLabel.text()


def test_the_panel_says_it_is_computing_and_stays_responsive(qtbot, setup):
    _viewer, widget, controller, _comm, hold = setup
    hold.hold()
    widget.previewButton.click()
    assert hold.started.wait(HOLD_LIMIT_S)
    assert widget.isPreviewPending()
    assert widget.summaryLabel.text() == COMPUTING_PREVIEW_TEXT
    # The event loop runs while the preview computes.
    ticked = []
    QtCore.QTimer.singleShot(0, lambda: ticked.append(True))
    qtbot.waitUntil(lambda: bool(ticked), timeout=TIMEOUT_MS)
    widget.minAreaSpin.setValue(5)          # the controls still answer
    assert widget.minAreaSpin.value() == 5
    hold.release.set()
    qtbot.waitUntil(lambda: not widget.isPreviewPending(), timeout=TIMEOUT_MS)
    assert "Preview:" in widget.summaryLabel.text()


def test_a_result_for_a_plane_no_longer_shown_is_dropped(qtbot, setup):
    viewer, widget, controller, _comm, hold = setup
    hold.hold()
    widget.previewButton.click()
    assert hold.started.wait(HOLD_LIMIT_S)
    viewer.dims.set_current_step(0, 2)      # the view moves on while it computes
    assert not widget.isPreviewPending()
    assert widget.summaryLabel.text() == VIEW_CHANGED_TEXT
    hold.release.set()
    qtbot.waitUntil(lambda: _idle(controller), timeout=TIMEOUT_MS)
    assert LABELS_PREVIEW not in _names(viewer)
    assert widget.summaryLabel.text() == VIEW_CHANGED_TEXT


def test_only_the_newest_request_is_drawn(qtbot, setup):
    viewer, widget, controller, _comm, hold = setup
    hold.hold()
    widget.previewButton.click()            # min area 10: two regions
    assert hold.started.wait(HOLD_LIMIT_S)
    widget.minAreaSpin.setValue(300)        # drops the small spot
    widget.previewButton.click()
    hold.release.set()
    qtbot.waitUntil(lambda: not widget.isPreviewPending(), timeout=TIMEOUT_MS)
    qtbot.waitUntil(lambda: _idle(controller), timeout=TIMEOUT_MS)
    assert int(viewer.layers[LABELS_PREVIEW].data.max()) == 1
    assert "Preview: 1 region(s)" in widget.summaryLabel.text()


def test_an_error_is_shown_in_the_status_line(qtbot, setup, monkeypatch):
    viewer, widget, _controller, _comm, _hold = setup

    def fail(job, image, params):
        raise ValueError("The plane has no finite pixels.")

    monkeypatch.setattr(SegmentationPreview, "apply", fail)
    widget.previewButton.click()
    qtbot.waitUntil(lambda: not widget.isPreviewPending(), timeout=TIMEOUT_MS)
    assert widget.summaryLabel.text() == "The plane has no finite pixels."
    assert LABELS_PREVIEW not in _names(viewer)


def test_closing_the_panel_drops_the_preview_and_the_thread_ends(qtbot, setup):
    viewer, widget, controller, _comm, hold = setup
    hold.hold()
    widget.previewButton.click()
    assert hold.started.wait(HOLD_LIMIT_S)
    widget.close()
    assert controller._previewRunner.wantedRequest() is None
    hold.release.set()
    qtbot.waitUntil(lambda: _idle(controller), timeout=TIMEOUT_MS)
    assert LABELS_PREVIEW not in _names(viewer)


# -- the runner itself ------------------------------------------------------


class _Job:
    """A preview job whose first computation can be held."""

    def __init__(self, value, gate=None, started=None):
        self.value = value
        self.gate = gate
        self.started = started

    def apply(self, _input, _params):
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            assert self.gate.wait(HOLD_LIMIT_S)
        return self.value


def test_a_superseded_request_never_reports(qtbot):
    import logging

    runner = PreviewRunner()
    finished = []
    runner.sigFinished.connect(lambda request_id, outcome: finished.append((request_id, outcome)))
    gate, started = threading.Event(), threading.Event()
    first = runner.request(_Job("old", gate, started), [None], {}, logging.getLogger(__name__))
    assert started.wait(HOLD_LIMIT_S)
    second = runner.request(_Job("new"), [None], {}, logging.getLogger(__name__))
    third = runner.request(_Job("newest"), [None], {}, logging.getLogger(__name__))
    gate.set()
    qtbot.waitUntil(lambda: not runner.isBusy(), timeout=TIMEOUT_MS)
    assert first < second < third
    assert [(request_id, outcome.results) for request_id, outcome in finished] == [(third, ["newest"])]
    assert runner.shutdown(3000)


def test_cancel_drops_the_running_request(qtbot):
    import logging

    runner = PreviewRunner()
    finished = []
    runner.sigFinished.connect(lambda request_id, outcome: finished.append(request_id))
    gate, started = threading.Event(), threading.Event()
    runner.request(_Job("old", gate, started), [None], {}, logging.getLogger(__name__))
    assert started.wait(HOLD_LIMIT_S)
    runner.cancel()
    gate.set()
    qtbot.waitUntil(lambda: not runner.isBusy(), timeout=TIMEOUT_MS)
    assert finished == []
    assert runner.shutdown(3000)
