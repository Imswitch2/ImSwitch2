"""Tiles outside the calibrated tilt area: ask at Start, do not hard-block."""

import json
from types import SimpleNamespace

import pytest

import imswitch.imcontrol.controller.controllers.TilingController as module
from imswitch.imcontrol.controller.controllers.TilingController import (
    TilingController, TilingRunSettings, _TiltStartDeclined,
)
from imswitch.imcontrol.model.workflows.spiral import SPIRAL, tile_moves
from imswitch.imcontrol.model.workflows.stage_tilt_compensation import (
    TiltAreaError, TiltPlane, TiltSafetyError, TiltSafetyLimits, plan_compensation,
)
from .test_tiling_tilt_dual_actuator import rig  # noqa: F401  (fixture)

MOVES = list(tile_moves(3, 3, SPIRAL))   # spans 200 x 200 µm at a 100 µm step


def _plane(bounds=50.0, sx=-0.004, sy=0.002):
    return TiltPlane(path='p', sha256='c' * 64, xy_positioner='Stage',
                     focus_positioner='Z', slope_x=sx, slope_y=sy,
                     x_bounds=(-bounds, bounds), y_bounds=(-bounds, bounds),
                     rms_residual_um=0.05)


def test_leaving_the_area_is_its_own_refusal_and_allowing_it_extrapolates_the_plane():
    with pytest.raises(TiltAreaError):
        plan_compensation(_plane(), moves=MOVES, step_um=100.0, limits=TiltSafetyLimits())
    with pytest.raises(TiltAreaError):
        plan_compensation(_plane(bounds=150), moves=MOVES, step_um=100.0,
                          limits=TiltSafetyLimits(), origin_xy=(100.0, 0.0))
    allowed = plan_compensation(_plane(), moves=MOVES, step_um=100.0,
                                limits=TiltSafetyLimits(), origin_xy=(0.0, 0.0),
                                allow_outside_area=True)
    inside = plan_compensation(_plane(bounds=300), moves=MOVES, step_um=100.0,
                               limits=TiltSafetyLimits(), origin_xy=(0.0, 0.0))
    assert allowed.deltas_um == inside.deltas_um


@pytest.mark.parametrize('limits, match', [
    (TiltSafetyLimits(max_abs_slope_um_per_mm=3.0), 'slope'),
    (TiltSafetyLimits(max_excursion_um=0.3, max_step_um=0.3), 'from the start'),
    (TiltSafetyLimits(max_step_um=0.2), 'in one move'),
])
def test_allowing_the_area_lifts_no_other_limit(limits, match):
    with pytest.raises(TiltSafetyError, match=match) as refused:
        plan_compensation(_plane(), moves=MOVES, step_um=100.0, limits=limits,
                          allow_outside_area=True)
    assert not isinstance(refused.value, TiltAreaError)


# -- the question at Start --------------------------------------------------

@pytest.fixture
def start(monkeypatch):
    asked = []
    answer = {'value': module.QtWidgets.QMessageBox.Yes}

    def warning(parent, title, text, *args, **kwargs):
        asked.append(text)
        return answer['value']

    monkeypatch.setattr(module.QtWidgets.QMessageBox, 'warning', warning)
    controller = TilingController.__new__(TilingController)
    controller._widget = None
    controller._setupInfo = SimpleNamespace(
        tiling=SimpleNamespace(xyPositioner='Stage'),
        positioners={'Stage': SimpleNamespace(axes=['X', 'Y'])})
    stage = SimpleNamespace(position={'X': 0.0, 'Y': 0.0})
    controller._master = SimpleNamespace(positionersManager={'Stage': stage})
    controller._syncPositionerFromHardware = lambda positioner: None
    controller._logger = SimpleNamespace(warning=lambda *a, **k: None,
                                         info=lambda *a, **k: None)
    limits = {'value': TiltSafetyLimits()}
    controller._tiltLimits = lambda: limits['value']

    def settings(plane):
        return TilingRunSettings(
            n_tiles_x=3, n_tiles_y=3, pattern=SPIRAL, step_um=100.0,
            blend_overlaps=False, intensity_correction=False, settle_s=0.0,
            register_tiles=False, orientation=(False, False, False),
            save_tiles=False, mode='free-running', scan_source_key='',
            detector_name='CAM', tilt_plane=plane)

    return SimpleNamespace(controller=controller, asked=asked, answer=answer,
                           stage=stage, limits=limits, settings=settings)


def test_a_run_inside_the_area_starts_without_a_question(start):
    settings = start.settings(_plane(bounds=300))
    assert start.controller._confirmTiltOutsideArea(settings) is settings
    assert not start.asked and not settings.tilt_allow_outside_area


def test_a_run_without_tilt_compensation_is_never_asked(start):
    settings = start.settings(None)
    assert start.controller._confirmTiltOutsideArea(settings) is settings
    assert not start.asked


def test_outside_the_area_asks_and_yes_allows_this_run_only(start):
    settings = start.settings(_plane(bounds=50))
    confirmed = start.controller._confirmTiltOutsideArea(settings)
    assert confirmed.tilt_allow_outside_area is True
    assert settings.tilt_allow_outside_area is False
    assert len(start.asked) == 1
    assert 'larger than the calibrated area' in start.asked[0]
    assert 'max |ΔZ| 0.60 µm' in start.asked[0]      # what the run would command
    assert TilingController._runScanKwargs(confirmed)['tilt_allow_outside_area'] is True
    assert 'tilt_allow_outside_area' not in TilingController._runScanKwargs(settings)
    # The next Start asks again: the answer is not remembered.
    start.controller._confirmTiltOutsideArea(settings)
    assert len(start.asked) == 2


def test_no_declines_the_start(start):
    start.answer['value'] = module.QtWidgets.QMessageBox.No
    with pytest.raises(_TiltStartDeclined):
        start.controller._confirmTiltOutsideArea(start.settings(_plane(bounds=50)))


def test_a_stage_position_outside_the_area_asks_even_when_the_span_fits(start):
    start.stage.position = {'X': 250.0, 'Y': 0.0}
    confirmed = start.controller._confirmTiltOutsideArea(start.settings(_plane(bounds=300)))
    assert confirmed.tilt_allow_outside_area is True
    assert 'outside the calibrated area' in start.asked[0]


def test_over_another_limit_there_is_no_question_only_the_refusal(start):
    start.limits['value'] = TiltSafetyLimits(max_excursion_um=0.3, max_step_um=0.3)
    with pytest.raises(TiltSafetyError, match='from the start'):
        start.controller._confirmTiltOutsideArea(start.settings(_plane(bounds=50)))
    assert not start.asked


# -- the run ----------------------------------------------------------------

def _run(rig, **kwargs):  # noqa: F811
    ctrl, xy, z, fine, source, folder = rig
    plane = TiltPlane(path=folder / 'tilt_fit.json', sha256='a' * 64,
                      xy_positioner='Stage', focus_positioner='Z',
                      slope_x=-.01, slope_y=-.003, x_bounds=(-50., 50.),
                      y_bounds=(-50., 50.), rms_residual_um=.05)
    ctrl._runScan(SimpleNamespace(xyPositioner='Stage', camera='CAM'),
                  n_tiles_x=3, n_tiles_y=3, pattern=SPIRAL, step_um=100.,
                  blend_overlaps=False, intensity_correction=False, settle_s=0.,
                  tilt_plane=plane, **kwargs)
    return ctrl, xy, z, source, folder


def test_unconfirmed_run_outside_the_area_still_moves_nothing(rig):  # noqa: F811
    ctrl, xy, z, source, _ = _run(rig)
    assert ctrl._logger.errors
    assert source.count == 0 and not z.moves and not xy.moves


def test_confirmed_run_outside_the_area_compensates_and_records_the_confirmation(rig):  # noqa: F811
    ctrl, xy, z, source, folder = _run(rig, tilt_allow_outside_area=True)
    assert not ctrl._logger.errors
    assert source.count == 9
    assert max(abs(sum(z.moves[:i])) for i in range(1, len(z.moves))) == pytest.approx(
        1.3)                      # |-0.01*100| + |-0.003*100|, a corner tile
    assert z.position == pytest.approx(0.) and xy.position == pytest.approx({'X': 0., 'Y': 0.})
    report = json.loads((folder / 'tiling' / 'tilt_validation.json').read_text())
    assert report['outside_calibrated_area_confirmed'] is True
    assert report['completed'] is True
