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
TRANSFORM = {"displayRotation": 90, "displayFlipX": True}   # DetectorInfo fields (setup format 2)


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
    setupInfo = SimpleNamespace(detectors={'Camera': SimpleNamespace(managerProperties={}, **TRANSFORM)})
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
    from imswitch.imcontrol.controller.display_transform import display_transform_of
    from imswitch.imcontrol.model.smartpipeline.roi_set import display_polygon_to_detector

    back = display_polygon_to_detector(shown.polygons[0], img.shape, display_transform_of(SimpleNamespace(**TRANSFORM)))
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


def test_the_advisor_needs_the_camera_calibration_before_it_gives_factors(panel):
    rng = np.random.default_rng(4)
    img, ids, kinds = field(rng, counts={"interphase": 3})
    panel.widget.enabledCheck.setChecked(True)
    panel.widget.advisorBox.setChecked(True)
    _frames(panel, img)
    view = panel.controller._lastResult.proposals[0]
    panel.widget.sigProposalAnswered.emit(view.id, True)
    _frames(panel, img, n=1)
    text = panel.widget.adviceLabel.text()
    assert text.startswith('ROI ') and 'SNR about' in text and "gain and offset" in text and ' x' not in text
    panel.widget.gainSpin.setValue(0.5)
    panel.widget.offsetSpin.setValue(5.0)
    _frames(panel, img, n=1)
    text = panel.widget.adviceLabel.text()
    assert 'SNR about' not in text and 'Bleaching budget after 8 measured frames' in text


def test_the_advisor_reads_a_large_frame_without_holding_the_gui(panel):
    """Review: full-frame dilations per ROI took about 0.8 s per result at 2048 x 2048."""
    import time

    big = np.kron(field(np.random.default_rng(6), counts={"interphase": 6})[0], np.ones((8, 8), np.float32))
    panel.widget.sizeSpin.setValue(160)
    panel.widget.enabledCheck.setChecked(True)
    panel.widget.advisorBox.setChecked(True)
    panel.widget.gainSpin.setValue(0.5)
    _frames(panel, big)
    for view in panel.controller._lastResult.proposals:
        panel.widget.sigProposalAnswered.emit(view.id, True)
    result = panel.controller._lastResult
    panel.controller._pixels(panel.controller._advised, result)          # first call builds the ring
    start = time.perf_counter()
    for _ in range(10):
        panel.controller._trackSignal(result)
        panel.controller._showAdvice()
    assert (time.perf_counter() - start) / 10 < 0.05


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


def test_loading_a_target_keeps_auto_accept_off_and_proposal_ids_apart(panel):
    """Review: the checkbox stayed bound to the old session, auto-accept came
    back while unticked, and new proposal ids hit the old ROIs."""
    img, ids, kinds = field(np.random.default_rng(7), counts={"interphase": 4, "debris": 2})
    panel.widget.enabledCheck.setChecked(True)
    _frames(panel, img)
    first = panel.controller._lastResult.proposals[0]
    panel.widget.sigProposalAnswered.emit(first.id, True)
    kept = len(panel.controller._rois)
    panel.controller._session.gate.open = True
    panel.widget.setAutoAcceptAvailable(True)
    panel.widget.autoAcceptCheck.setChecked(True)
    assert panel.controller._session.gate.active
    panel.controller.loadProfile('(new)')
    session = panel.controller._session
    assert not panel.widget.autoAcceptCheck.isChecked() and not session.gate.enabled
    session.gate.open = True
    assert not session.gate.active                               # unticked box: no auto-accept
    panel.widget.setAutoAcceptAvailable(True)
    panel.widget.autoAcceptCheck.setChecked(True)
    assert session.gate.active                                   # the box drives the new session
    _frames(panel, img)
    again = panel.controller._lastResult.proposals[0]
    panel.widget.sigProposalAnswered.emit(again.id, False)        # may reuse an old id: must not remove the old ROI
    assert len(panel.controller._rois) == kept


def test_newsample_and_a_closed_gate_untick_auto_accept(panel):
    session = panel.controller._session
    session.gate.open = True
    panel.widget.setAutoAcceptAvailable(True)
    panel.widget.autoAcceptCheck.setChecked(True)
    panel.widget.newSampleButton.click()
    assert not panel.widget.autoAcceptCheck.isChecked() and not session.gate.enabled


def test_a_loaded_target_shows_its_settings(panel, tmp_path):
    from imswitch.imcontrol.model.autoroi.profiles import TargetProfile, save_profile
    from imswitch.imcontrol.model.autoroi.proposer import ProposerSettings

    save_profile(TargetProfile('Spots 0.8', ProposerSettings(mode='spots', sensitivity=0.8, object_size_px=7)))
    panel.controller.loadProfile('Spots 0.8')
    assert panel.widget.settings() == {'mode': 'spots', 'sensitivity': 0.8, 'object_size_px': 7.0}
    assert panel.controller._session.settings.mode == 'spots'


# -- the overlay's hit test -------------------------------------------------------------

def test_a_click_finds_the_innermost_outline_it_falls_in():
    square = [[0, 0], [0, 10], [10, 10], [10, 0]]
    assert point_in_polygon((5, 5), square) and not point_in_polygon((11, 5), square)
    viewer = SimpleNamespace(layers=[], mouse_drag_callbacks=[])
    overlay = AutoRoiOverlay(viewer)
    overlay._polygons = [np.array(square, float), np.array([[2, 2], [2, 4], [4, 4], [4, 2]], float)]
    overlay._ids = [7, 8]
    assert overlay.proposal_at((3, 3)) == 8 and overlay.proposal_at((8, 8)) == 7 and overlay.proposal_at((20, 0)) == 0


class _Event:
    def __init__(self, position, button=1):
        self.position, self.button, self.type = position, button, 'mouse_press'


def _overlayWithSquare():
    viewer = SimpleNamespace(layers=[], mouse_drag_callbacks=[])
    overlay = AutoRoiOverlay(viewer)
    overlay._layer = SimpleNamespace(visible=True, world_to_data=lambda p: np.asarray(p, float))
    overlay._polygons = [np.array([[0, 0], [0, 10], [10, 10], [10, 0]], float)]
    overlay._ids, overlay._clickable = [5], True
    answers = []
    overlay.sigProposalAnswered.connect(lambda i, a: answers.append((i, a)))
    return overlay, answers


def _drive(overlay, event, moves=()):
    gen = overlay._onClick(None, event)
    if gen is None or next(gen, StopIteration) is StopIteration:
        return                                    # the callback declined at the press
    for position in moves:
        event.type, event.position = 'mouse_move', position
        next(gen, None)
    event.type = 'mouse_release'
    next(gen, None)


def test_a_click_answers_but_a_pan_that_starts_on_an_outline_does_not(qapp):
    overlay, answers = _overlayWithSquare()
    _drive(overlay, _Event((5, 5), button=2))
    assert answers == [(5, False)]
    _drive(overlay, _Event((5, 5)), moves=[(6, 6), (30, 40)])
    assert answers == [(5, False)]
    overlay._layer.visible = False
    _drive(overlay, _Event((5, 5)))
    assert answers == [(5, False)]
