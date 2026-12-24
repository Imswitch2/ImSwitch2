"""Scanning only the regions of a mask (regions.py): one smooth path, lines
on pixel centres, moves within the devices' limits, measured on its lines
only and gridded on the whole field."""
import json

import numpy as np
import pytest

from imswitch.imcontrol.model import SetupInfo
from imswitch.imcontrol.model.managers.scan_engines.NidaqScanEngine import NidaqScanEngine
from imswitch.imcontrol.model.scan_program.engine import setup_channels
from imswitch.imcontrol.model.scan_program.program import ProgramError
from imswitch.imcontrol.model.scan_program.regions import (
    LINE, MOVE, RegionPlanError, move_windows, plan_regions, region_scan_program,
)
from imswitch.imcontrol.model.scan_program.scan_info import TRAJECTORY_KEY
from imswitch.imcontrol.model.scan_program.serialize import program_from_dict, program_to_dict
from imswitch.imcontrol.model.scan_program.trajectory import (
    GridAccumulator, limits_refusals, path_positions, realize_trajectory,
)

RATE = 100_000
SETUP_FILE = 'imswitch/_data/user_defaults/imcontrol_setups/mock/point_scanning/expert_mock_scan_setup.json'
with open(SETUP_FILE) as _file:
    SETUP_DICT = json.load(_file)
SETUP = SetupInfo.from_json(json.dumps(SETUP_DICT), infer_missing=True)
LASER = list(SETUP_DICT['lasers'])[1]
#: The mock galvos' own limits (µm/µs, µm/µs²).
LIMITS = {d: {k: SETUP_DICT['positioners'][d]['managerProperties'][k] for k in ('maxVelocityUmPerUs', 'maxAccelerationUmPerUs2')}
          for d in ('X', 'Y')}
FIRST = (-10.0, -10.0)
PIXEL = 0.5
DWELL = 1e-5


def _mask():
    """A 40 x 40 field (20 µm) with a wide region, a tall region and a dot."""
    mask = np.zeros((40, 40), bool)
    mask[5:9, 3:30] = True          # wide: 4 rows x 27 columns
    mask[15:38, 33:37] = True       # tall: 23 rows x 4 columns
    yy, xx = np.mgrid[0:40, 0:40]
    mask |= (yy - 25) ** 2 + (xx - 12) ** 2 <= 16     # a disc
    return mask


def _plan(mask=None, **changes):
    kwargs = dict(first_um=FIRST, pixel_um=PIXEL, dwell_s=DWELL, devices=('X', 'Y'), limits=LIMITS)
    kwargs.update(changes)
    return plan_regions(_mask() if mask is None else mask, **kwargs)


def _program(plan, **changes):
    kwargs = dict(x_device='X', y_device='Y', approach_s=5e-3)
    kwargs.update(changes)
    return region_scan_program(plan, **kwargs)


def _realize(program):
    return realize_trajectory(program, RATE, captured_um={'X': 0.0, 'Y': 0.0})


def test_each_line_window_lands_on_its_own_pixel_and_moves_are_binned_nowhere():
    plan = _plan()
    realized = _realize(_program(plan))
    assert realized.grid.shape == (40, 40) and realized.grid.first_um == FIRST
    bins = realized.window_bins()
    active = realized.active
    # every measured window is centred exactly on a pixel centre
    centres = realized.centres_um[active]
    offsets = (centres - np.asarray(FIRST)) / PIXEL
    assert np.allclose(offsets, np.round(offsets), atol=1e-6)
    # each scanned pixel is measured once; together they are the rows' spans
    counts = np.bincount(bins[active], minlength=40 * 40).reshape(40, 40)
    assert counts.max() == 1
    assert counts.sum() == plan.summary['pixels_scanned']
    assert np.all(counts[_mask()] == 1)          # every mask pixel is scanned
    assert np.all(bins[~active] == -1)


def test_unscanned_pixels_are_nan_and_scanned_ones_hold_their_values():
    plan = _plan()
    realized = _realize(_program(plan))
    truth = np.arange(1600, dtype=float).reshape(40, 40)
    flat = truth.ravel()
    bins = realized.window_bins()
    accumulator = GridAccumulator(realized.grid, 'mean')
    values = np.where(bins >= 0, flat[np.clip(bins, 0, None)], 1e9)   # moves would spoil it
    accumulator.add(bins, values, realized.window_seconds())
    image = accumulator.image()
    scanned = np.isfinite(image)
    assert np.allclose(image[scanned], truth[scanned], rtol=1e-12, atol=1e-9)
    assert scanned.sum() == plan.summary['pixels_scanned']
    assert not scanned[0].any()                  # the empty first row stays NaN


def test_the_path_stays_within_the_galvos_limits_and_has_no_jumps():
    realized = _realize(_program(_plan()))
    assert limits_refusals(realized, LIMITS) == []
    for device in ('X', 'Y'):
        x = realized.positions_um[device]
        a = np.abs(np.diff(x, 2)) * RATE ** 2 / 1e12      # µm/µs²
        assert a.max() <= LIMITS[device]['maxAccelerationUmPerUs2'] * 1.0001


def test_moves_join_lines_with_their_position_and_velocity():
    plan = _plan()
    program = _program(plan)
    traj = program.trajectory
    for k in np.nonzero(plan.kind == MOVE)[0][:20]:
        t0 = plan.first_window[k] * DWELL
        t1 = (plan.first_window[k] + plan.windows[k]) * DWELL
        eps = 1e-12      # the path moves 5e4 µm/s x 2 eps across the join
        a, b = path_positions(traj, np.array([t0 - eps, t0 + eps])).T
        assert np.allclose(a, b, atol=1e-6)
        c, d = path_positions(traj, np.array([t1 - eps, t1 + eps])).T
        assert np.allclose(c, d, atol=1e-6)
        assert np.allclose(plan.v1[k], plan.v0[k + 1])     # velocity carries into the line


def test_a_move_is_as_short_as_the_limits_allow_in_whole_windows():
    v = np.array([1e5, 1e5])
    a = np.array([1e8, 1e8])
    p0, v0 = (0.0, 0.0), (5e4, 0.0)
    p1, v1 = (0.0, 0.5), (-5e4, 0.0)           # a turnaround onto the next row
    n = move_windows(p0, v0, p1, v1, DWELL, v, a)
    from imswitch.imcontrol.model.scan_program.regions import _move_peaks
    _, acc = _move_peaks(*(np.asarray(x, float) for x in (p0, v0, p1, v1)), n * DWELL)
    _, acc_shorter = _move_peaks(*(np.asarray(x, float) for x in (p0, v0, p1, v1)), (n - 1) * DWELL)
    # within the limits with the planner's 2 % margin, and one window less is not
    assert np.all(acc <= a * 0.98 * (1 + 1e-9)) and np.any(acc_shorter > a * 0.98)
    # and never shorter than the time-optimal (bang-bang) reversal, 2v/a
    assert n * DWELL >= 2 * 5e4 / 1e8


def test_each_region_is_scanned_along_its_longer_side():
    plan = _plan()
    lines = plan.kind == LINE
    v = plan.v0[lines]
    along_x = np.count_nonzero(v[:, 0] != 0)
    along_y = np.count_nonzero(v[:, 1] != 0)
    # the wide region (4 rows) is scanned along x in 4 lines, the tall one
    # (4 columns) along y in 4 lines; the disc either way
    assert along_x >= 4 and along_y >= 4
    forced = _plan(fast_axis='x')
    assert np.all(forced.v0[forced.kind == LINE][:, 1] == 0)
    assert forced.summary['lines'] > plan.summary['lines']


def test_the_laser_is_on_for_lines_only():
    plan = _plan()
    program = _program(plan, laser=LASER)
    realized = _realize(program)
    line = realized.digital[LASER]
    approach = realized.approach_ticks
    path = line[approach:approach + realized.path_ticks]
    expected = np.zeros(realized.path_ticks, bool)
    for start, end in plan.line_intervals_s():
        expected[int(round(start * RATE)):int(round(end * RATE))] = True
    assert np.array_equal(path, expected)
    assert not line[:approach].any() and not line[approach + realized.path_ticks:].any()


def test_a_regions_program_reads_back_from_its_json():
    program = _program(_plan(), laser=LASER)
    again = program_from_dict(json.loads(json.dumps(program_to_dict(program))))
    assert again == program
    assert np.array_equal(_realize(again).window_bins(), _realize(program).window_bins())


def test_the_nidaq_compiles_a_regions_scan_onto_the_whole_field():
    nidaq = NidaqScanEngine(None, nidaqManager=None, setupInfo=SETUP)
    program = _program(_plan(), laser=LASER)
    compiled = nidaq.compile(program, setup_channels(SETUP), captured_um={'X': 0, 'Y': 0})
    traj = compiled.scanInfoDict[TRAJECTORY_KEY]
    conversion = SETUP.positioners['X'].managerProperties['conversionFactor']
    assert np.allclose(compiled.signalDict['scanSignalsDict']['X'] * conversion,
                       compiled.schedule.positions_um['X'])
    assert traj['grid']['shape'] == [40, 40]
    assert (np.asarray(traj['bin']) == -1).any()
    assert traj['provenance_counts']['active_windows']


@pytest.mark.parametrize('change, message', [
    (dict(limits={'X': {'maxVelocityUmPerUs': 0.1}, 'Y': LIMITS['Y']}), 'declares no maxVelocityUmPerUs and maxAccelerationUmPerUs2'),
    (dict(dwell_s=1e-6), 'above a maxVelocityUmPerUs'),
    (dict(fast_axis='z'), "fast_axis is 'auto'"),
])
def test_a_plan_that_cannot_be_made_says_why(change, message):
    with pytest.raises(RegionPlanError, match=message):
        _plan(**change)


def test_an_empty_mask_or_a_stretched_path_is_refused():
    with pytest.raises(RegionPlanError, match='no region'):
        _plan(mask=np.zeros((10, 10), bool))
    program = _program(_plan())
    traj = program.trajectory
    with pytest.raises(ProgramError, match='Plan it again rather than stretch it'):
        path_positions(type(traj)(traj.devices, traj.pattern, traj.params, traj.duration_s * 2,
                                  traj.approach_s, traj.pixel_um), np.array([0.0]))


def test_tiny_regions_can_be_left_out():
    mask = np.zeros((20, 20), bool)
    mask[2:8, 2:8] = True
    mask[15, 15] = True
    assert _plan(mask=mask).summary['regions'] == 2
    assert _plan(mask=mask, min_pixels=2).summary['regions'] == 1


# ---------------------------------------------------------------------------
# A regions program runs only as planned (review of M1)
# ---------------------------------------------------------------------------

def _with(program, **changes):
    import dataclasses
    trajectory = dataclasses.replace(program.trajectory, **{k: v for k, v in changes.items()
                                                            if k != 'step_s'})
    return dataclasses.replace(program, trajectory=trajectory,
                               step_s=changes.get('step_s', program.step_s))


@pytest.mark.parametrize('change, message', [
    (dict(step_s=2 * DWELL), 'made for a dwell'),
    (dict(pixel_um=1.0), 'made on 0.5 µm pixels'),
    (dict(duration_s='+4us'), 'Plan it again rather than stretch it'),
])
def test_a_regions_program_changed_after_planning_is_refused(change, message):
    from imswitch.imcontrol.model.scan_program.schedule import ScheduleRefused
    program = _program(_plan())
    if change.get('duration_s') == '+4us':
        change = dict(duration_s=program.trajectory.duration_s + 4e-6)
    with pytest.raises(ScheduleRefused, match=message):
        realize_trajectory(_with(program, **change), 1_000_000, captured_um={'X': 0.0, 'Y': 0.0})


def test_nothing_after_the_plans_last_window_is_measured():
    from imswitch.imcontrol.model.scan_program.regions import _regions_active
    plan = _plan()
    params = plan.as_params()
    total = plan.duration_s
    t = np.array([total - 0.5 * DWELL, total + 0.25 * DWELL])
    assert _regions_active(params, t, total).tolist() == [True, False]


def test_the_plan_reports_how_far_turnarounds_reach_and_refuses_beyond_bounds():
    plan = _plan()
    extent = plan.summary['path_extent_um']
    field = (FIRST[0] - PIXEL / 2, FIRST[0] + 40 * PIXEL - PIXEL / 2)
    assert extent['X'][0] < field[0] or extent['X'][1] > field[1]      # turnarounds overshoot
    roomy = {d: (v[0] - 1.0, v[1] + 1.0) for d, v in extent.items()}
    assert _plan(bounds_um=roomy).summary['duration_s'] == plan.summary['duration_s']
    tight = {'X': (FIRST[0] - 1.0, FIRST[0] + 21.0), 'Y': (FIRST[1] - 1.0, FIRST[1] + 21.0)}
    with pytest.raises(RegionPlanError, match='turns around beyond what the scanners may reach'):
        _plan(bounds_um=tight)


def test_scanned_pixels_are_counted_once_and_the_chosen_axes_are_named():
    yy, xx = np.mgrid[0:30, 0:30]
    r2 = (yy - 15) ** 2 + (xx - 15) ** 2
    mask = (r2 <= 100) & (r2 >= 36)                 # an annulus ...
    mask |= r2 <= 1                                  # ... with a dot in its hole
    plan = _plan(mask=mask)
    assert plan.summary['pixels_scanned'] <= plan.summary['line_windows']
    assert plan.summary['pixels_scanned'] == plan.summary['line_windows'] - 5   # the dot, scanned twice
    assert len(plan.summary['fast_axes']) == plan.summary['regions']
    assert set(plan.summary['fast_axes']) <= {'x', 'y'}


def test_a_full_field_raster_is_bidirectional_without_flyback_and_on_pixels():
    from imswitch.imcontrol.model.scan_program.regions import plan_raster
    plan = plan_raster((20, 30), first_um=FIRST, pixel_um=PIXEL, dwell_s=DWELL, devices=('X', 'Y'),
                       limits=LIMITS)
    lines = plan.kind == LINE
    assert plan.summary['lines'] == 20 and plan.summary['pixels_scanned'] == 600
    vx = plan.v0[lines][:, 0]
    assert np.all(vx[::2] > 0) and np.all(vx[1::2] < 0)          # alternate directions
    realized = _realize(_program(plan))
    assert limits_refusals(realized, LIMITS) == []
    counts = np.bincount(realized.window_bins()[realized.active], minlength=40 * 40)
    assert counts.max() == 1 and counts.sum() == 600
    # every move is a turnaround onto the next row: it ends where the line
    # before it ended, one pixel down, so there is no flyback across the field
    moves = plan.kind == MOVE
    assert np.allclose(plan.p1[moves][:, 0], plan.p0[moves][:, 0])
    assert np.allclose(plan.p1[moves][:, 1] - plan.p0[moves][:, 1], PIXEL)
    # and none takes more than twice the time-optimal reversal 2 v / a
    v = PIXEL / DWELL
    a = LIMITS['X']['maxAccelerationUmPerUs2'] * 1e12
    assert plan.windows[moves].max() * DWELL <= 2 * (2 * v / a)
