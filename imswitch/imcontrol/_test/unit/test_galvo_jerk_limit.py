"""GalvoScanDesigner's jerk limit (``maxJerkUmPerUs3`` in a scanning positioner's
managerProperties, µm/µs³).

The designer turns ``maxJerkUmPerUs3`` into the smooth-scan spline's transition time
``dt_fix = maxAccelerationUmPerUs2 / maxJerkUmPerUs3`` (µs), the largest over the smooth axes; without
a ``maxJerkUmPerUs3`` it keeps the historical 1e-2 µs. That choice is what is tested
here, through ``make_signal`` as the scan uses it. (This file replaces one
that was written against an API that never existed and was always skipped.)

A longer transition reshapes the samples around each turn-around: on this
scan (100 kHz, maxAccelerationUmPerUs2 0.05) maxJerkUmPerUs3 0.05 (1 µs) moves about half the
samples by up to 0.3 V, 0.02 (2.5 µs) by up to 1 V; from about 5 µs on the
sample count can change by one; and one so long that the spline's knots stop
increasing (10 µs) is refused (last test).
"""
import numpy as np
import pytest

from imswitch.imcontrol.model.signaldesigners.GalvoScanDesigner import GalvoScanDesigner

from .test_galvo_scan_designer import _params, _setup

VEL_ACC = ',"maxVelocityUmPerUs":0.5,"maxAccelerationUmPerUs2":0.05'


def _design(extra=''):
    designer = GalvoScanDesigner()
    signal, positions, scan_info = designer.make_signal(_params(), _setup(VEL_ACC + extra))
    return designer, signal, positions, scan_info


def _dt_fix(designer):
    return designer._GalvoScanDesigner__dt_fix


def test_without_maxJerkUmPerUs3_the_transition_time_is_the_historical_one():
    designer, signal, positions, _ = _design()
    assert _dt_fix(designer) == pytest.approx(1e-2)
    assert list(positions) == [10, 10] and np.all(np.isfinite(signal['X']))


def test_maxJerkUmPerUs3_sets_the_transition_time_to_maxAccelerationUmPerUs2_over_maxJerkUmPerUs3():
    designer, _, _, _ = _design(',"maxJerkUmPerUs3":0.05')
    assert _dt_fix(designer) == pytest.approx(0.05 / 0.05)


def test_a_maxJerkUmPerUs3_giving_the_historical_time_leaves_the_waveform_identical():
    _, without, positionsWithout, infoWithout = _design()
    designer, withLimit, positionsWith, infoWith = _design(',"maxJerkUmPerUs3":5')   # 0.05 / 5 = 1e-2
    assert _dt_fix(designer) == pytest.approx(1e-2)
    for axis in ('X', 'Y'):
        assert np.array_equal(np.asarray(without[axis]), np.asarray(withLimit[axis]))
    assert list(positionsWithout) == list(positionsWith)
    assert infoWithout['img_dims'] == infoWith['img_dims']


def test_the_jerk_limit_does_not_change_the_image_geometry():
    _, plain, positionsPlain, infoPlain = _design()
    _, limited, positionsLimited, infoLimited = _design(',"maxJerkUmPerUs3":0.05')
    assert list(positionsPlain) == list(positionsLimited)
    assert infoPlain['img_dims'] == infoLimited['img_dims']
    assert len(plain['X']) == len(limited['X'])


def test_a_longer_transition_reshapes_the_turn_arounds_more():
    _, plain, _, _ = _design()
    change = {}
    for jerk in (0.5, 0.05, 0.02):
        _, limited, _, _ = _design(f',"maxJerkUmPerUs3":{jerk}')
        assert len(limited['X']) == len(plain['X'])
        change[jerk] = float(np.abs(np.asarray(limited['X']) - np.asarray(plain['X'])).max())
    assert 0 < change[0.5] < change[0.05] < change[0.02]
    assert change[0.05] == pytest.approx(0.30, abs=0.02)      # volts, this scan


def test_a_maxJerkUmPerUs3_too_small_for_the_scan_is_refused_not_turned_into_a_bad_waveform():
    # 0.05 / 0.005 = 10 µs of transition: the spline's knots stop increasing
    with pytest.raises(ValueError, match='non-increasing time knots'):
        _design(',"maxJerkUmPerUs3":0.005')
