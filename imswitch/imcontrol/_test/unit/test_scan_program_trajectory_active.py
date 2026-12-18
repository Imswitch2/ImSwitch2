"""A pattern may measure part of its path and grid onto a field it does not
cover everywhere (``Pattern.active``, ``Pattern.extent``): the windows outside
stay in the stream but are binned nowhere, and the grid is the field."""
import numpy as np
import pytest

from imswitch.imcontrol.model.scan_program.program import ScanProgram, Trajectory
from imswitch.imcontrol.model.scan_program.scan_info import TRAJECTORY_KEY, trajectory_scan_info
from imswitch.imcontrol.model.scan_program.schedule import ScheduleRefused
from imswitch.imcontrol.model.scan_program.trajectory import (
    Grid, GridAccumulator, PATTERNS, Pattern, realize_trajectory,
)

RATE = 100_000


def _line(params, t, duration):
    # x sweeps 0..10 µm along the path, y stays 0
    return np.vstack([10.0 * t / duration, np.zeros_like(t)])


@pytest.fixture
def halves(monkeypatch):
    """A test pattern measured only in its first and last fifth, gridded on a
    20 x 3 field starting at (-2, -1) µm."""
    pattern = Pattern('test-halves', 'Halves', 2, (), _line,
                      active=lambda p, t, d: (t < 0.2 * d) | (t >= 0.8 * d),
                      extent=lambda p: ((-2.0, -1.0), (20, 3)))
    monkeypatch.setitem(PATTERNS, pattern.id, pattern)
    return pattern


def _program(pattern='test-halves'):
    return ScanProgram(loops=(), drives=(), step_s=1e-3,
                       trajectory=Trajectory(('X', 'Y'), pattern, {}, 0.1, 0.0, 1.0))


def test_windows_outside_the_active_part_are_in_the_stream_but_binned_nowhere(halves):
    realized = realize_trajectory(_program(), RATE, captured_um={'X': 0.0, 'Y': 0.0})
    assert len(realized.window_ticks) == 100                     # every window still read
    assert realized.active.sum() == 40                           # 20 + 20 measured
    bins = realized.window_bins()
    assert np.all(bins[~realized.active] == -1) and np.all(bins[realized.active] >= 0)
    assert realized.active_ranges() == [[0, 20], [80, 100]]
    info = trajectory_scan_info(realized, ['x', 'y'])[TRAJECTORY_KEY]
    assert np.array_equal(info['bin'], bins)
    provenance = info['provenance_counts']
    assert provenance['active_windows'] == [[0, 20], [80, 100]]
    assert provenance['windows_binned'] == 40


def test_the_grid_is_the_patterns_field_and_unreached_bins_stay_nan(halves):
    realized = realize_trajectory(_program(), RATE, captured_um={'X': 0.0, 'Y': 0.0})
    assert realized.grid == Grid(('X', 'Y'), (-2.0, -1.0), 1.0, (20, 3))
    accumulator = GridAccumulator(realized.grid, 'counts')
    accumulator.add(realized.window_bins(), np.ones(100), realized.window_seconds())
    image = accumulator.image()
    assert image.shape == (3, 20)
    # only the middle row is on the path; x 0..2 and 8..10 µm are measured
    measured = np.isfinite(image)
    assert not measured[0].any() and not measured[2].any()
    assert measured[1, 2:5].all() and measured[1, 10:13].all()   # x = 0..2 and 8..10 µm
    assert not measured[1, 6:9].any()                           # the inactive middle
    assert np.nansum(accumulator.coverage()) == pytest.approx(40e-3)


def test_a_pattern_that_measures_nowhere_is_refused(monkeypatch):
    monkeypatch.setitem(PATTERNS, 'test-none', Pattern(
        'test-none', 'None', 2, (), _line, active=lambda p, t, d: np.zeros_like(t, dtype=bool)))
    with pytest.raises(ScheduleRefused, match='measures in none'):
        realize_trajectory(_program('test-none'), RATE, captured_um={'X': 0.0, 'Y': 0.0})


def test_a_negative_bin_is_skipped_by_the_accumulator():
    accumulator = GridAccumulator(Grid(('X',), (0.0,), 1.0, (3,)), 'counts')
    accumulator.add(np.array([0, -1, 2, -1]), np.array([5.0, 100.0, 7.0, 100.0]),
                    np.array([1.0, 1.0, 1.0, 1.0]))
    assert np.array_equal(np.nan_to_num(accumulator.image(), nan=-9), [5.0, -9, 7.0])
    assert accumulator.coverage().tolist() == [1.0, 0.0, 1.0]


def test_a_pattern_without_active_or_extent_behaves_as_before():
    program = ScanProgram(loops=(), drives=(), step_s=1e-3, trajectory=Trajectory(
        ('X', 'Y'), 'circle', {'center_um': [0.0, 0.0], 'radius_um': 2.0, 'turns': 1}, 0.1, 0.0, 0.5))
    realized = realize_trajectory(program, RATE, captured_um={'X': 2.0, 'Y': 0.0})
    assert realized.window_active is None and realized.active.all()
    assert 'active_windows' not in realized.provenance('counts')
    assert np.array_equal(realized.window_bins(), realized.grid.flat_index(realized.centres_um))
