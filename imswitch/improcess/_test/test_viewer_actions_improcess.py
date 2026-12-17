"""ImProcess right-click actions: what is offered for which result, the order
by recent use, and that an ROI lands in the right pixels of a scaled layer."""
import os
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("qtpy")
from qtpy import QtWidgets  # noqa: E402

from imswitch.imcommon.model.viewer_actions import (  # noqa: E402
    LINE, POINT, RECT, GestureContext, ViewerActionConfig, ViewerActionRegistry,
)
from imswitch.improcess.controller.viewer_actions_improcess import (  # noqa: E402
    ACTION_CROP, ACTION_PROCESS, ACTION_PROFILE, ACTION_ROI_RECT, ImProcessViewerActions,
    RecentProcessors, orderProcessors,
)
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.localization_result import LocalizationResult  # noqa: E402
from imswitch.improcess.view.ROIManagerWidget import ROIManagerWidget  # noqa: E402

from .test_localization_result import _sample_locs  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class _Signal:
    def __init__(self, handler):
        self._handler = handler
        self.emitted = []

    def emit(self, value):
        self.emitted.append(value)
        self._handler(value)


class _View:
    def __init__(self, viewer):
        self.reconstructionWidget = SimpleNamespace(napariViewer=viewer)
        self.widgets = {}
        self.roi = None
        self.sigLoadProcessorRequested = _Signal(self._load)

    def _load(self, toolId):
        if toolId == 'roi-manager' and self.roi is None:
            self.roi = ROIManagerWidget(self.reconstructionWidget.napariViewer)
            self.widgets['roi-manager'] = self.roi

    def getRuntimeAnalysisWidget(self, toolId):
        return self.widgets.get(toolId)


class _Recon:
    def __init__(self, result):
        self.result = result

    def getActiveResult(self):
        return self.result


class _Toolbar:
    def __init__(self):
        self.calls = []

    def cropRegion(self, rows, cols, copy=False):
        self.calls.append((rows, cols, copy))
        return True


def _viewer(scale=(1.0, 1.0), translate=(0.0, 0.0)):
    from napari.components import ViewerModel

    viewer = ViewerModel()
    viewer.add_image(np.arange(64 * 64, dtype=float).reshape(64, 64), name='img',
                     scale=scale, translate=translate)
    return viewer


def _make(tmp_path, result, viewer=None, qapp=None):
    viewer = viewer or _viewer()
    view = _View(viewer)
    toolbar = _Toolbar()
    actions = ImProcessViewerActions(
        view, _Recon(result), toolbar,
        registry=ViewerActionRegistry(configLoader=ViewerActionConfig),
        recent=RecentProcessors(str(tmp_path / 'recent.json')), attachHandler=False)
    return actions, view, toolbar, viewer


def _image():
    return ArrayProcessingResult('img', np.zeros((8, 32, 32), dtype=np.float32), ['Z', 'Y', 'X'])


def _offered(actions, context):
    return {a.actionId: (ok, reason) for a, ok, reason in actions.registry.actionsFor(context)}


def test_actions_per_gesture_and_layer(qapp, tmp_path):
    actions, _view, _tb, viewer = _make(tmp_path, _image())
    layer = viewer.layers[0]
    point = _offered(actions, GestureContext(POINT, [(1, 1)], layer=layer))
    rect = _offered(actions, GestureContext(RECT, [(1, 1), (5, 5)], layer=layer))
    line = _offered(actions, GestureContext(LINE, [(1, 1), (5, 5)], layer=layer))
    assert 'improcess.reset-view' in point and ACTION_PROFILE not in point
    assert ACTION_ROI_RECT in rect and ACTION_CROP in rect
    assert ACTION_PROFILE in line and ACTION_ROI_RECT not in line
    # without an image under the pointer the pixel actions say why they are off
    bare = _offered(actions, GestureContext(RECT, [(1, 1), (5, 5)], layer=None))
    assert bare[ACTION_ROI_RECT][0] is False and bare[ACTION_ROI_RECT][1]


def test_recent_processors_come_first_then_alphabetical(tmp_path):
    entries = [('b', 'Bravo', ''), ('a', 'Alpha', ''), ('c', 'Charlie', ''), ('d', 'delta', '')]
    assert [e[0] for e in orderProcessors(entries, ['c', 'd'])] == ['c', 'd', 'a', 'b']
    recent = RecentProcessors(str(tmp_path / 'r.json'), keep=3)
    for pid in ['x', 'y', 'z', 'x', 'w']:
        recent.use(pid)
    assert recent.load() == ['w', 'x', 'z']


def test_submenu_for_an_image_and_for_a_localization_table(qapp, tmp_path):
    actions, _view, _tb, viewer = _make(tmp_path, _image())
    image_ids = [pid for pid, _l, _s in actions.proposedProcessors()]
    assert 'projection' in image_ids and 'stack-subset' in image_ids
    actions._recon.result = LocalizationResult('blink', _sample_locs(5), pixel_size_nm=100.0)
    loc_ids = [pid for pid, _l, _s in actions.proposedProcessors()]
    assert 'smlm-filter' in loc_ids
    assert 'projection' not in loc_ids and loc_ids != image_ids
    actions._recon.result = None
    ctx = GestureContext(POINT, [(1, 1)], layer=viewer.layers[0])
    ok, reason = _offered(actions, ctx)[ACTION_PROCESS]
    assert not ok and 'result' in reason.lower()


def test_choosing_a_processor_opens_its_panel_and_remembers_it(qapp, tmp_path):
    actions, view, _tb, viewer = _make(tmp_path, _image())
    actions.chooseProcessor('projection')
    assert view.sigLoadProcessorRequested.emitted == ['projection']
    first = [pid for pid, _l, _s in actions.proposedProcessors()][0]
    assert first == 'projection'


def test_roi_from_rectangle_is_in_data_pixels_of_a_scaled_layer(qapp, tmp_path):
    viewer = _viewer(scale=(10.0, 10.0), translate=(5.0, 5.0))
    actions, view, _tb, viewer = _make(tmp_path, _image(), viewer)
    layer = viewer.layers[0]
    # world (rows 55..155, cols 105..205)  ->  data pixels rows 5..15, cols 10..20
    context = GestureContext(RECT, [(55.0, 105.0), (155.0, 205.0)], layer=layer, viewer=viewer)
    assert actions.registry.run(actions.registry._actions[ACTION_ROI_RECT], context)
    rois = view.roi.rois()
    assert len(rois) == 1
    assert tuple(rois[0].bounds) == pytest.approx((5, 15, 10, 20)) or \
        tuple(rois[0].bounds) == pytest.approx((10, 20, 5, 15))


def test_crop_passes_data_pixel_ranges(qapp, tmp_path):
    viewer = _viewer(scale=(2.0, 2.0))
    actions, _view, toolbar, viewer = _make(tmp_path, _image(), viewer)
    context = GestureContext(RECT, [(4.0, 6.0), (20.0, 30.0)], layer=viewer.layers[0])
    assert actions.registry.run(actions.registry._actions[ACTION_CROP], context)
    assert toolbar.calls == [((2, 10), (3, 15), False)]
