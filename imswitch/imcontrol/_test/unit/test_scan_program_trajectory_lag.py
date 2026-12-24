"""A scanner that trails its command (``lag_s``, the setup's
``trajectoryLagUs``): its windows are binned where the beam was, not where it
was told to be, the path's events follow the beam, and the waveforms are the
command, unchanged. Simulated only: the lagging scanner is a shifted command."""
import copy
import json

import numpy as np
import pytest

from imswitch.imcontrol.model import SetupInfo
from imswitch.imcontrol.model.managers.scan_engines.NidaqScanEngine import NidaqScanEngine
from imswitch.imcontrol.model.scan_program.engine import setup_channels
from imswitch.imcontrol.model.scan_program.regions import plan_raster, region_scan_program
from imswitch.imcontrol.model.scan_program.scan_info import TRAJECTORY_KEY, trajectory_scan_info
from imswitch.imcontrol.model.scan_program.schedule import ScheduleRefused
from imswitch.imcontrol.model.scan_program.trajectory import (
    GridAccumulator, path_positions, realize_trajectory,
)

RATE = 100_000
SETUP_FILE = 'imswitch/_data/user_defaults/imcontrol_setups/mock/point_scanning/expert_mock_scan_setup.json'
with open(SETUP_FILE) as _file:
    SETUP_DICT = json.load(_file)
LASER = list(SETUP_DICT['lasers'])[1]
LIMITS = {d: {k: SETUP_DICT['positioners'][d]['managerProperties'][k] for k in ('maxVelocityUmPerUs', 'maxAccelerationUmPerUs2')}
          for d in ('X', 'Y')}
PIXEL = 0.5
DWELL = 1e-5
LAG = 40e-6                       # four windows


def _raster_program(laser=None):
    plan = plan_raster((16, 24), first_um=(-6.0, -4.0), pixel_um=PIXEL, dwell_s=DWELL,
                       limits=LIMITS)
    return plan, region_scan_program(plan, x_device='X', y_device='Y', approach_s=5e-3,
                                      laser=laser)


def _realize(program, lag_s=None):
    return realize_trajectory(program, RATE, captured_um={'X': 0.0, 'Y': 0.0}, lag_s=lag_s)


def test_windows_are_binned_at_the_command_a_lag_earlier():
    _, program = _raster_program()
    plain = _realize(program)
    lagged = _realize(program, {'X': LAG})
    t = (lagged.window_start - lagged.approach_ticks + lagged.window_ticks / 2) / RATE
    expected_x = path_positions(program.trajectory, np.clip(t - LAG, 0, None))[0]
    assert np.allclose(lagged.centres_um[:, 0], expected_x)
    assert np.array_equal(lagged.centres_um[:, 1], plain.centres_um[:, 1])   # Y has no lag
    # the waveforms are the command either way
    for device in ('X', 'Y'):
        assert np.array_equal(lagged.positions_um[device], plain.positions_um[device])
    # the first windows, before the beam reaches the path, measure nothing
    assert not lagged.active[:4].any()
    assert lagged.provenance('counts')['position_lag_s'] == {'X': LAG}
    # a recording keeps the command, which an offline regrid lags again
    info = trajectory_scan_info(lagged, ['x', 'y'])[TRAJECTORY_KEY]
    assert np.array_equal(info['centres_um'], plain.centres_um)
    assert np.array_equal(info['binned_centres_um'], lagged.centres_um)


def test_no_lag_or_a_zero_lag_is_exactly_the_command():
    _, program = _raster_program(LASER)
    plain = _realize(program)
    zero = _realize(program, {'X': 0.0, 'Y': 0})
    assert np.array_equal(zero.window_bins(), plain.window_bins())
    assert np.array_equal(zero.digital[LASER], plain.digital[LASER])
    assert 'position_lag_s' not in zero.provenance('counts')


def test_the_lines_laser_follows_the_beam():
    _, program = _raster_program(LASER)
    plain = _realize(program).digital[LASER]
    lagged = _realize(program, {'X': LAG, 'Y': LAG / 2}).digital[LASER]
    shift = int(round(LAG * RATE))                 # the larger of the two lags
    assert np.array_equal(lagged[shift:], plain[:-shift]) and not lagged[:shift].any()


@pytest.mark.parametrize('lag, message', [
    (-1e-6, 'a delay, zero or more'),
    (float('nan'), 'a delay, zero or more'),
    (10.0, 'not shorter than'),
    ('soon', 'is not a number'),
])
def test_an_impossible_lag_is_refused(lag, message):
    _, program = _raster_program()
    with pytest.raises(ScheduleRefused, match=message):
        _realize(program, {'X': lag})


def _image(x, y):
    """A sample with sharp vertical edges between pixel centres: bright for 1.2 < x < 3.2 µm."""
    return np.where((x > 1.2) & (x < 3.2), 100.0, 0.0) + 0.0 * y


def _simulate(realized, true_lag_s):
    """Counts each window would see from a scanner trailing by ``true_lag_s``."""
    t = (realized.window_start - realized.approach_ticks + realized.window_ticks / 2) / RATE
    beam = path_positions(realized.program.trajectory, np.clip(t - true_lag_s, 0, None))
    return _image(beam[0], beam[1])


def _gridded(realized, counts):
    accumulator = GridAccumulator(realized.grid, 'counts')
    accumulator.add(realized.window_bins(), counts, realized.window_seconds())
    return accumulator.image()


def test_a_bidirectional_raster_of_a_lagging_scanner_is_sharp_only_with_its_lag():
    """Without the lag, alternate lines are displaced in opposite directions
    (the bidirectional tearing); binned with the true lag the image is the
    sample's."""
    _, program = _raster_program()
    truth_realized = _realize(program)
    truth = _gridded(truth_realized, _simulate(truth_realized, 0.0))
    torn_realized = _realize(program)
    torn = _gridded(torn_realized, _simulate(torn_realized, LAG))
    fixed_realized = _realize(program, {'X': LAG, 'Y': LAG})
    fixed = _gridded(fixed_realized, _simulate(fixed_realized, LAG))
    both = np.isfinite(truth) & np.isfinite(fixed)
    assert both.sum() >= 0.9 * np.isfinite(truth).sum()
    assert np.array_equal(fixed[both], truth[both])
    error_torn = np.nanmean(np.abs(torn - truth))
    assert error_torn > 10.0                         # a 4-pixel tear at each edge


def test_the_nidaq_bins_with_each_positioners_trajectory_lag():
    setup = copy.deepcopy(SETUP_DICT)
    setup['positioners']['X']['managerProperties']['trajectoryLagUs'] = LAG * 1e6
    setup_info = SetupInfo.from_json(json.dumps(setup), infer_missing=True)
    nidaq = NidaqScanEngine(None, nidaqManager=None, setupInfo=setup_info)
    _, program = _raster_program()
    compiled = nidaq.compile(program, setup_channels(setup_info), captured_um={'X': 0, 'Y': 0})
    traj = compiled.scanInfoDict[TRAJECTORY_KEY]
    assert traj['provenance_counts']['position_lag_s'] == {'X': pytest.approx(LAG)}
    assert np.array_equal(traj['bin'], _realize(program, {'X': LAG}).window_bins())
    plain = NidaqScanEngine(None, nidaqManager=None,
                            setupInfo=SetupInfo.from_json(json.dumps(SETUP_DICT), infer_missing=True))
    again = plain.compile(program, setup_channels(setup_info), captured_um={'X': 0, 'Y': 0})
    assert np.array_equal(again.signalDict['scanSignalsDict']['X'],
                          compiled.signalDict['scanSignalsDict']['X'])


@pytest.mark.parametrize('lags', [{'X': LAG, 'Y': 1.5 * LAG}, {'Y': LAG}, {'X': LAG}])
def test_axes_with_their_own_lags_bin_each_pixel_once_and_nothing_on_the_edges(lags):
    """A window with one axis on a line and the other still turning is not
    measured, and nothing off the grid is clipped onto its edge pixels."""
    plan, program = _raster_program()
    lagged = _realize(program, lags)
    bins = lagged.window_bins()
    counts = np.bincount(bins[bins >= 0], minlength=lagged.grid.shape[0] * lagged.grid.shape[1])
    assert counts.max() == 1
    # unmeasured: the start (before the beam is on the path), the path's
    # last lag (the read ends with the command), and where the axes' lags
    # differ, that difference at both ends of every line -- one axis is
    # already turning while the other is still on the line
    lag_windows = int(round(max(lags.values()) / DWELL))
    relative = int(round((max(lags.get('X', 0), lags.get('Y', 0))
                          - min(lags.get('X', 0), lags.get('Y', 0))) / DWELL))
    lines = plan.summary['lines']
    lost = plan.summary['pixels_scanned'] - counts.sum()
    assert lost <= 2 * lag_windows + 2 * lines * relative
    if relative:
        assert lost >= lines * relative                  # the loss is real, and stated
