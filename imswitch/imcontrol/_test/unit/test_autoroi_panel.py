"""The Auto ROI panel, offscreen: live frames in, proposals on a rotated and
mirrored live view, answers by click, accepted ROIs out as a ROI set, the
advisor's text, profiles. No device is commanded (simulated only)."""
import importlib
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.imcontrol._test.unit._autoroi_fields import field, truth_of
from imswitch.imcontrol._test.unit.test_smartpipeline_live import FakeDetector, FakeDetectorsManager
from imswitch.imcontrol._test.unit.test_smartpipeline_panel import _CommChannel, _waitFor
from imswitch.imcontrol.model.smartpipeline.roi_set import RoiSet
from imswitch.imcontrol.view.widgets.AutoRoiWidget import AutoRoiWidget
from imswitch.imcontrol.view.widgets._autoroi_overlay import AutoRoiOverlay, point_in_polygon

controllerModule = importlib.import_module('imswitch.imcontrol.controller.controllers.AutoRoiController')
profilesModule = importlib.import_module('imswitch.imcontrol.model.autoroi.profiles')

SIZE = 256
TRANSFORM = {"displayRotation": "90", "displayFlipX": "True"}


class _Overlay:
    def __init__(self):
        self.shown = None

    def show(self, name, polygons, states, ids, asked):
        self.shown = SimpleNamespace(name=name, polygons=[np.asarray(p) for p in polygons], states=list(states),
                                     ids=list(ids), asked=list(asked))

    def hide(self):
        self.shown = None


@pytest.fixture
def panel(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(controllerModule, '_roisFolderPath', str(tmp_path / 'rois'))
    monkeypatch.setattr(profilesModule, 'profile_dir', lambda root=None: str(tmp_path / 'profiles'))
    detectors = FakeDetectorsManager([FakeDetector(shape=(SIZE, SIZE), binning=1, frameStart=(0, 0))])
    master = SimpleNamespace(detectorsManager=detectors)
    setupInfo = SimpleNamespace(detectors={'Camera': SimpleNamespace(managerProperties=TRANSFORM)})
    commChannel = _CommChannel()
    widget = AutoRoiWidget(None)
    widget.overlay = _Overlay()
    controller = controllerModule.AutoRoiController(setupInfo, commChannel, master, widget=widget, factory=None,
                                                    moduleCommChannel=ModuleCommunicationChannel())
    yield SimpleNamespace(controller=controller, widget=widget, comm=commChannel, overlay=widget.overlay,
                          tmp=tmp_path)
    controller.closeEvent()


def _frames(panel, image, n=3):
    """Offer ``n`` frames one at a time and wait until each is drawn."""
    for _ in range(n):
        before = panel.controller._shownFrames
        panel.comm.sigUpdateImage.emit('Camera', image + 0.0, False, None, True)
        _waitFor(lambda: panel.controller._shownFrames > before)


def test_nothing_is_proposed_until_the_switch_is_on(panel):
    img, ids, kinds = field(np.random.default_rng(0))
    panel.comm.sigUpdateImage.emit('Camera', img, False, None, True)
    assert panel.controller._worker is None and panel.overlay.shown is None
    assert panel.widget.cameraCombo.currentText() == 'Camera'


def test_proposals_are_drawn_on_the_displayed_image(panel):
    img, ids, kinds = field(np.random.default_rng(1), counts={"interphase": 4})
    panel.widget.enabledCheck.setChecked(True)
    _frames(panel, img)
    shown = panel.overlay.shown
    assert shown.name == 'Camera' and len(shown.ids) >= 4 and set(shown.states) == {'unsure'}
    # rotated 90 degrees and mirrored: a box near the top-left of the camera is not drawn there
    view = panel.controller._lastResult.proposals[0]
    from imswitch.imcontrol.controller.display_transform import display_transform_from_properties
    from imswitch.imcontrol.model.smartpipeline.roi_set import display_polygon_to_detector

    back = display_polygon_to_detector(shown.polygons[0], img.shape, display_transform_from_properties(TRANSFORM))
    np.testing.assert_allclose(back.min(axis=0), np.array(view.box[:2]) - 0.5, atol=1e-6)
    assert 'proposals' in panel.widget.statusLabel.text() and 'ms per frame' in panel.widget.statusLabel.text()


def test_answers_build_the_roi_set_and_teach_the_model(panel):
    img, ids, kinds = field(np.random.default_rng(2), counts={"interphase": 5, "debris": 3})
    panel.widget.enabledCheck.setChecked(True)
    _frames(panel, img)
    result = panel.controller._lastResult
    tracks = panel.controller._session.tracker.tracks
    truth = truth_of([tracks[v.id].candidate for v in result.proposals], ids, kinds)
    for view, kind in zip(result.proposals, truth):
        panel.widget.sigProposalAnswered.emit(view.id, kind == 'interphase')
    rois = panel.controller._rois
    assert isinstance(rois, RoiSet) and len(rois) == truth.count('interphase')
    assert {v['source'] for v in rois.info.values()} == {'auto'} and rois.detector == 'Camera'
    assert 'yes' in panel.widget.learnedLabel.text() and 'Learner:' in panel.widget.learnerLabel.text()
    assert panel.controller._session.status()['trained']
    before = len(rois)
    panel.widget.undoButton.click()                  # takes back the last answer, and its ROI if it was a yes
    assert len(panel.controller._rois) == before - (1 if truth[-1] == 'interphase' else 0)
    assert panel.controller._session.status()['answers'] == len(truth) - 1


def test_accepted_rois_save_as_a_set_the_smart_pipeline_loads(panel, monkeypatch):
    img, ids, kinds = field(np.random.default_rng(3), counts={"interphase": 3})
    panel.widget.enabledCheck.setChecked(True)
    _frames(panel, img)
    for view in panel.controller._lastResult.proposals:
        panel.widget.sigProposalAnswered.emit(view.id, True)
    target = panel.tmp / 'mine'
    monkeypatch.setattr(panel.widget, 'askForRoisPath', lambda folder: str(target))
    panel.widget.saveRoisButton.click()
    loaded = RoiSet.load(str(target))
    assert len(loaded) == len(panel.controller._rois) and 'Load ROIs' in panel.widget.statusLabel.text()


def test_a_proposal_that_left_the_view_says_so(panel):
    panel.widget.enabledCheck.setChecked(True)
    panel.controller.answer(999, True)
    assert 'gone' in panel.widget.statusLabel.text()


def test_the_advisor_reports_snr_and_suggestions_only(panel):
    rng = np.random.default_rng(4)
    img, ids, kinds = field(rng, counts={"interphase": 3})
    panel.widget.enabledCheck.setChecked(True)
    panel.widget.advisorBox.setChecked(True)
    _frames(panel, img)
    view = panel.controller._lastResult.proposals[0]
    panel.widget.sigProposalAnswered.emit(view.id, True)
    _frames(panel, img, n=1)
    text = panel.widget.adviceLabel.text()
    assert text.startswith('ROI ') and 'relative' in text and ('SNR' in text)
    panel.widget.gainSpin.setValue(0.5)
    panel.widget.offsetSpin.setValue(5.0)
    _frames(panel, img, n=1)
    assert 'relative' not in panel.widget.adviceLabel.text()
    assert 'Bleaching budget after 8 frames' in panel.widget.adviceLabel.text()


def test_a_saved_target_loads_with_its_answers(panel, monkeypatch):
    img, ids, kinds = field(np.random.default_rng(5), counts={"interphase": 4, "debris": 3})
    panel.widget.enabledCheck.setChecked(True)
    _frames(panel, img)
    tracks = panel.controller._session.tracker.tracks
    result = panel.controller._lastResult
    truth = truth_of([tracks[v.id].candidate for v in result.proposals], ids, kinds)
    for view, kind in zip(result.proposals, truth):
        panel.widget.sigProposalAnswered.emit(view.id, kind == 'interphase')
    monkeypatch.setattr(panel.widget, 'askForProfileName', lambda: 'Big nuclei')
    panel.widget.saveProfileButton.click()
    assert [panel.widget.profileCombo.itemText(i) for i in range(panel.widget.profileCombo.count())] == \
        ['(new)', 'Big nuclei']
    panel.controller.loadProfile('(new)')
    assert panel.controller._session.status()['answers'] == 0
    panel.controller.loadProfile('Big nuclei')
    assert panel.controller._session.status()['answers'] == len(truth)
    assert panel.controller._worker is not None          # still running after the switch


# -- the overlay's hit test -------------------------------------------------------------

def test_a_click_finds_the_innermost_outline_it_falls_in():
    square = [[0, 0], [0, 10], [10, 10], [10, 0]]
    assert point_in_polygon((5, 5), square) and not point_in_polygon((11, 5), square)
    viewer = SimpleNamespace(layers=[], mouse_drag_callbacks=[])
    overlay = AutoRoiOverlay(viewer)
    overlay._polygons = [np.array(square, float), np.array([[2, 2], [2, 4], [4, 4], [4, 2]], float)]
    overlay._ids = [7, 8]
    assert overlay.proposal_at((3, 3)) == 8 and overlay.proposal_at((8, 8)) == 7 and overlay.proposal_at((20, 0)) == 0
