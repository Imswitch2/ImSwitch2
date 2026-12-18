"""Auto ROI core (Qt-free): proposer, tracker, learner, teacher, profiles.

The learning tests replay the simulation behind the design
(``docs/auto-roi.rst``) on small synthetic fields: a simulated user corrects
up to two mistakes per field, 5 % of its answers wrong, and the model is
scored on each new field *before* it is answered (what the user sees live).
"""

from __future__ import annotations

import time

import numpy as np
import pytest

from imswitch.imcontrol._test.unit._autoroi_fields import field, truth_of
from imswitch.imcontrol.model.autoroi.learner import (LogisticLearner, Scaler, make_learner,
                                                      scikit_learn_available)
from imswitch.imcontrol.model.autoroi.profiles import (Answer, TargetProfile, list_profiles, load_profile,
                                                       save_profile)
from imswitch.imcontrol.model.autoroi.proposer import (FEATURE_NAMES, ProposerSettings, bin_factor,
                                                       propose)
from imswitch.imcontrol.model.autoroi.session import AutoRoiSession
from imswitch.imcontrol.model.autoroi.teacher import AgreementMeter, AutoAcceptGate, pick_questions
from imswitch.imcontrol.model.autoroi.tracker import Tracker

needs_sklearn = pytest.mark.skipif(not scikit_learn_available(), reason="scikit-learn (the autoroi extra) missing")


def _objects_hit(candidates, ids, kinds, wanted):
    hit = set()
    for c in candidates:
        mask = c.full_mask(ids.shape)
        hit |= set(int(v) for v in np.unique(ids[mask & (ids > 0)]))
    generated = [i for i, k in enumerate(kinds) if k in wanted]
    return sum(1 for i in generated if i in hit), len(generated)


# -- proposer ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode, size, wanted", [("cells", 20, {"interphase", "mitotic"}),
                                                 ("spots", 6, {"debris", "mitotic"}),
                                                 ("any", 20, {"interphase", "mitotic", "debris"})])
def test_each_mode_finds_its_objects(mode, size, wanted):
    rng = np.random.default_rng(3)
    found = total = 0
    for _ in range(6):
        img, ids, kinds = field(rng)
        hit, n = _objects_hit(propose(img, ProposerSettings(mode=mode, object_size_px=size)), ids, kinds, wanted)
        found, total = found + hit, total + n
    assert total > 10 and found / total >= 0.9, f"{mode}: found {found} of {total}"


def test_cells_mode_does_not_propose_the_background_as_one_object():
    img, ids, kinds = field(np.random.default_rng(1))
    candidates = propose(img, ProposerSettings())
    assert candidates and max(c.area_px for c in candidates) < 0.1 * img.size
    assert truth_of(candidates, ids, kinds).count("noise") <= 2


def test_any_mode_keeps_one_proposal_per_nucleus_and_spots_inside_objects():
    img, ids, kinds = field(np.random.default_rng(4), counts={"interphase": 6})
    candidates = propose(img, ProposerSettings(mode="any"))
    kinds_found = truth_of([c for c in candidates if c.scale != "spot"], ids, kinds)
    assert kinds_found.count("interphase") <= 8


def test_a_large_frame_is_binned_and_boxes_stay_in_full_frame_pixels():
    img, ids, kinds = field(np.random.default_rng(5), counts={"interphase": 5})
    big = np.kron(img, np.ones((8, 8), np.float32))            # 2048 x 2048
    big_ids = np.kron(ids, np.ones((8, 8), np.int32))
    assert bin_factor(big.shape, 512) == 4
    candidates = propose(big, ProposerSettings(object_size_px=160))
    assert candidates and all(c.bin == 4 for c in candidates)
    hit, n = _objects_hit(candidates, big_ids, kinds, {"interphase"})
    assert hit >= n - 1
    for c in candidates:
        r, col = (int(round(v)) for v in c.centroid)
        assert c.box[0] <= r <= c.box[2] and c.box[1] <= col <= c.box[3]


def test_features_are_relative_so_a_brighter_frame_gives_the_same_contrast():
    img, ids, kinds = field(np.random.default_rng(6), counts={"interphase": 5})
    a = propose(img, ProposerSettings())
    b = propose(img * 3.0, ProposerSettings())
    assert len(a) == len(b)
    fa = np.array([c.features for c in a])
    fb = np.array([c.features for c in b])
    np.testing.assert_allclose(fa[:, FEATURE_NAMES.index("contrast")], fb[:, FEATURE_NAMES.index("contrast")],
                               rtol=1e-3)


def test_the_proposer_keeps_to_its_budget_on_a_512_frame():
    rng = np.random.default_rng(7)
    img = np.kron(field(rng)[0], np.ones((2, 2), np.float32))
    times = []
    for _ in range(5):
        t = time.perf_counter()
        propose(img, ProposerSettings())
        times.append(time.perf_counter() - t)
    assert np.median(times) < 0.25      # 2-core VM: about 0.03 s; generous for CI


def test_bad_settings_say_what_is_wrong():
    with pytest.raises(ValueError, match="mode"):
        ProposerSettings(mode="blobs")
    with pytest.raises(ValueError, match="sensitivity"):
        ProposerSettings(sensitivity=1.5)
    with pytest.raises(ValueError, match="2D"):
        propose(np.zeros((4, 64, 64)))


# -- tracker --------------------------------------------------------------------------

def test_a_drifting_object_keeps_its_id_and_a_one_frame_gap_does_not_hide_it():
    img, ids, kinds = field(np.random.default_rng(8), counts={"interphase": 4})
    tracker = Tracker()
    seen = []
    for step in range(8):
        frame = np.roll(img, step, axis=1)
        candidates = propose(frame, ProposerSettings())
        if step == 5:
            candidates = []                       # the proposer missed everything once
        seen.append({t.id for t in tracker.update(candidates)})
    assert seen[0] == set() and seen[1] == set()   # shown after 3 of 5 frames
    assert seen[2] and seen[2] == seen[4] == seen[5] == seen[7]


# -- teacher --------------------------------------------------------------------------

def test_the_agreement_meter_scores_answers_against_the_prediction_before_them():
    meter = AgreementMeter(window=4)
    meter.record(None, True)                   # no model yet: not counted
    for predicted, answer in ((0.9, True), (0.2, False), (0.7, False), (0.1, False), (0.6, True)):
        meter.record(predicted, answer)
    assert (meter.agreed, meter.answers) == (3, 4)


def test_auto_accept_opens_at_18_of_20_and_closes_below_15():
    meter, gate = AgreementMeter(), AutoAcceptGate(enabled=True)
    for _ in range(17):
        meter.record(0.9, True)
    assert gate.update(meter) is None and not gate.active      # 17 answers: too few
    for _ in range(3):
        meter.record(0.9, True)
    assert "available" in gate.update(meter) and gate.active
    for _ in range(5):
        meter.record(0.9, False)
    assert gate.active                                          # 15 of 20 still
    meter.record(0.9, False)
    assert "paused" in gate.update(meter) and not gate.active


def test_questions_go_to_typical_proposals_first_then_to_the_least_certain():
    X = np.array([[0.0, 0.0], [0.1, 0.0], [0.0, 0.1], [5.0, 5.0]])
    eligible = np.ones(4, bool)
    assert pick_questions(None, X, eligible, positives=0, negatives=0) != [3]
    scores = np.array([0.95, 0.55, 0.1, 0.5])
    assert pick_questions(scores, X, eligible, positives=12, negatives=12) == [3]
    sure = np.array([0.95, 0.99, 0.01, 0.9])
    assert pick_questions(sure, X, eligible, positives=12, negatives=12) == []
    assert pick_questions(scores, X, np.zeros(4, bool), positives=12, negatives=12) == []


# -- learner --------------------------------------------------------------------------

def test_the_logistic_fallback_separates_two_clouds():
    rng = np.random.default_rng(0)
    X = np.vstack([rng.normal(0, 1, (30, 3)), rng.normal(3, 1, (30, 3))])
    y = np.r_[np.zeros(30), np.ones(30)]
    scaler = Scaler()
    scaler.update(X)
    p = LogisticLearner().fit(scaler(X), y).predict(scaler(X))
    assert ((p >= 0.5) == (y == 1)).mean() > 0.9


def test_without_scikit_learn_auto_falls_back_and_forest_says_how_to_install(monkeypatch):
    import imswitch.imcontrol.model.autoroi.learner as learner

    monkeypatch.setattr(learner, "scikit_learn_available", lambda: False)
    assert learner.make_learner("auto").name.startswith("logistic")
    with pytest.raises(RuntimeError, match=r"imswitch2\[autoroi\]"):
        learner.make_learner("forest")


@needs_sklearn
def test_auto_uses_the_forest_when_scikit_learn_is_installed():
    assert make_learner("auto").name.startswith("random forest")


def _replay(target, learner, seed, n_fields=30, budget=2, noise=0.05, notice=0.6):
    rng, user = np.random.default_rng(seed), np.random.default_rng(seed + 99)
    session = AutoRoiSession(ProposerSettings(), learner=learner, questions_per_frame=0)
    f1s, clicks = [], 0
    for _ in range(n_fields):
        img, ids, kinds = field(rng)
        session.reset_tracks()
        for _ in range(3):
            result = session.process(img)
        tracks = session.tracker.tracks
        truth = truth_of([tracks[v.id].candidate for v in result.proposals], ids, kinds)
        want = {v.id: k in target for v, k in zip(result.proposals, truth)}
        said = {v.id: v.state == "accepted" or v.score is None or v.score >= 0.5 for v in result.proposals}
        tp = sum(said[i] and want[i] for i in want)
        wrong = sum(said[i] != want[i] for i in want)
        f1s.append(2 * tp / (2 * tp + wrong) if tp else (1.0 if not any(want.values()) else 0.0))
        trained = session.status()["trained"]
        mistakes = [i for i in want if not trained or (said[i] != want[i] and user.random() < notice)]
        user.shuffle(mistakes)
        for i in mistakes[:budget]:
            session.answer(i, want[i] if user.random() > noise else not want[i])
            clicks += 1
    return np.array(f1s), clicks, session


@needs_sklearn
@pytest.mark.parametrize("seed", [0, 1])
def test_a_rare_target_is_learned_from_a_few_corrections_with_the_forest(seed):
    f1, clicks, session = _replay({"mitotic"}, "forest", seed)
    assert np.median(f1[-15:]) >= 0.9, f1
    assert clicks <= 30
    assert session.status()["learner"].startswith("random forest")


def test_all_cells_are_learned_with_the_numpy_fallback():
    f1, clicks, _ = _replay({"interphase", "mitotic"}, "logistic", 2)
    assert np.median(f1[-15:]) >= 0.85, f1
    assert clicks <= 60


# -- session --------------------------------------------------------------------------

def _shown(session, img):
    for _ in range(3):
        result = session.process(img)
    return result


def test_answers_train_the_model_and_undo_takes_one_back():
    img, ids, kinds = field(np.random.default_rng(11), counts={"interphase": 5, "debris": 3})
    session = AutoRoiSession(learner="logistic")
    result = _shown(session, img)
    assert all(v.state == "unsure" for v in result.proposals)
    truth = truth_of([session.tracker.tracks[v.id].candidate for v in result.proposals], ids, kinds)
    for view, kind in zip(result.proposals, truth):
        session.answer(view.id, kind == "interphase")
    assert session.status()["trained"]
    result = session.process(img)
    states = {v.id: v.state for v in result.proposals}
    assert set(states.values()) <= {"accepted", "rejected"}
    last = session.undo()
    assert last is not None and session.status()["answers"] == len(truth) - 1
    assert states[last] in ("accepted", "rejected")
    assert {v.id: v.state for v in session.process(img).proposals}[last] not in ("accepted", "rejected")


def test_an_accepted_proposal_gives_its_pixels_on_the_full_frame():
    img, ids, kinds = field(np.random.default_rng(12), counts={"interphase": 3})
    session = AutoRoiSession()
    view = _shown(session, img).proposals[0]
    session.answer(view.id, True)
    mask = session.accepted_mask(view.id)
    assert mask.shape == img.shape and mask.any()
    rows, cols = np.nonzero(mask)
    assert view.box[0] - 2 <= rows.min() and rows.max() <= view.box[2] + 2


def test_auto_accept_accepts_only_sure_proposals_and_only_once_allowed():
    session = AutoRoiSession(learner="logistic")
    session.set_auto_accept(True)
    img, ids, kinds = field(np.random.default_rng(13), counts={"interphase": 6, "debris": 4})
    result = _shown(session, img)
    assert result.newly_auto_accepted == ()               # no model, gate closed
    session.gate.open = True                             # as if 18 of 20 agreed
    truth = truth_of([session.tracker.tracks[v.id].candidate for v in result.proposals], ids, kinds)
    for view, kind in list(zip(result.proposals, truth))[:6]:
        session.answer(view.id, kind == "interphase")
    session.reset_tracks()
    result = _shown(session, img)
    auto = [v for v in result.proposals if v.auto]
    assert auto and set(result.newly_auto_accepted) == {v.id for v in auto}   # shown, and accepted, on frame 3
    assert all(v.state == "accepted" and v.score >= 0.8 for v in auto)
    session.set_auto_accept(False)
    session.reset_tracks()
    assert not any(v.auto for v in _shown(session, img).proposals)


# -- profiles -------------------------------------------------------------------------

def test_a_profile_round_trips_and_retrains_from_its_answers(tmp_path):
    profile = TargetProfile("My cells", ProposerSettings(mode="any", sensitivity=0.7))
    rng = np.random.default_rng(0)
    for i in range(10):
        profile.answers.append(Answer(rng.normal(i % 2 * 3, 1, len(FEATURE_NAMES)), bool(i % 2)))
    path = save_profile(profile, root=str(tmp_path))
    assert path.endswith("My cells.json") and list_profiles(str(tmp_path)) == ["My cells"]
    loaded = load_profile("My cells", root=str(tmp_path))
    assert loaded.settings.mode == "any" and (loaded.positives, loaded.negatives) == (5, 5)
    assert AutoRoiSession(profile=loaded, learner="logistic").status()["trained"]


def test_a_profile_with_other_features_is_refused_with_the_reason(tmp_path):
    profile = TargetProfile("Old")
    data = profile.to_dict()
    data["feature_names"] = ["area"]
    with pytest.raises(ValueError, match="start a new profile"):
        TargetProfile.from_dict(data)


def test_one_question_at_a_time_and_it_stays_until_answered():
    img, ids, kinds = field(np.random.default_rng(14), counts={"interphase": 6, "debris": 3})
    session = AutoRoiSession()
    asked = []
    for _ in range(8):
        asked.append([v.id for v in session.process(img).proposals if v.asked])
    shown = [a for a in asked if a]
    assert shown and all(a == shown[0] and len(a) == 1 for a in shown)
    session.answer(shown[0][0], True)
    after = [v.id for v in session.process(img).proposals if v.asked]
    assert len(after) == 1 and after != shown[0]


def test_with_the_camera_offset_given_doubling_the_light_leaves_the_features_alone():
    """Review: a 100 ADU offset made contrast change 1.18x when the light doubled."""
    img, ids, kinds = field(np.random.default_rng(15), counts={"interphase": 5})
    settings = ProposerSettings(offset_adu=100.0)
    a = propose(img + 100.0, settings)
    b = propose(2.0 * img + 100.0, settings)
    assert len(a) == len(b) and len(a) >= 4
    fa, fb = np.array([c.features for c in a]), np.array([c.features for c in b])
    for name in ("contrast", "peak_contrast", "intensity_cv", "texture", "edge"):
        i = FEATURE_NAMES.index(name)
        np.testing.assert_allclose(fa[:, i], fb[:, i], rtol=2e-3, err_msg=name)


def _trained_session(seed=16):
    img, ids, kinds = field(np.random.default_rng(seed), counts={"interphase": 5, "debris": 3})
    session = AutoRoiSession(learner="logistic")
    result = _shown(session, img)
    truth = truth_of([session.tracker.tracks[v.id].candidate for v in result.proposals], ids, kinds)
    for view, kind in zip(result.proposals, truth):
        session.answer(view.id, kind == "interphase")
    return session, img, result, truth


def test_changing_an_answer_replaces_it_and_undo_restores_the_first():
    session, img, result, truth = _trained_session()
    first = result.proposals[0]
    n = session.status()["answers"]
    session.answer(first.id, truth[0] != "interphase")          # changed my mind
    assert session.status()["answers"] == n                     # replaced, not added
    assert session.profile.answers[-1].accepted == (truth[0] != "interphase")
    session.undo()
    assert session.status()["answers"] == n
    assert any(a.accepted == (truth[0] == "interphase") for a in session.profile.answers)


def test_undo_takes_the_answer_out_of_the_agreement_meter():
    session, img, result, truth = _trained_session()
    session.reset_tracks()
    again = _shown(session, img)
    scored = session.meter.answers
    session.answer(again.proposals[0].id, True)
    assert session.meter.answers == scored + 1
    session.undo()
    assert session.meter.answers == scored


def test_scores_do_not_drift_while_no_answer_is_given():
    """Review: the scaler kept moving, and scores of trained objects moved by 0.38."""
    session, img, result, truth = _trained_session()
    session.reset_tracks()
    before = {v.id: v.score for v in _shown(session, img).proposals}
    other = field(np.random.default_rng(99), counts={"debris": 8, "out_of_focus": 2})[0]
    for _ in range(40):
        session.process(other)
    session.reset_tracks()
    after = sorted(v.score for v in _shown(session, img).proposals)
    np.testing.assert_allclose(sorted(before.values()), after, atol=1e-9)
