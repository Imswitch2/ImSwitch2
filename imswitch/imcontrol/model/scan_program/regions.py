"""Scanning only regions of a field: one smooth path over a mask.

A coarse image is segmented into a mask; this module plans one galvo path that
measures only the mask's regions, and records it as the ``regions`` trajectory
pattern (docs/expert-scanning.rst, "Scanning only regions").

The plan, per connected region of the mask:

- a serpentine of straight lines at constant speed ``pixel / dwell`` --
  the region's fast axis along its longer side, unless one is asked for --
  each line exactly as long as the region's span in that row (or column);
- the regions visited in a short order (nearest next, by the time-optimal
  lower bound of the move between them);
- between lines and between regions, a smooth move: a quintic in each axis
  that joins the two lines with their positions and velocities and has zero
  acceleration at both ends, so position, velocity and acceleration are
  continuous along the whole path. A move lasts the fewest whole measurement
  windows for which it stays within each device's ``maxVelocityUmPerUs`` and
  ``maxAccelerationUmPerUs2``.

Every line and move lasts a whole number of measurement windows, and lines
start half a pixel before their first pixel centre: window k of a line is
then centred on pixel k of it. Only line windows are measured
(``Pattern.active``); the image is the whole field (``Pattern.extent``),
NaN where nothing was scanned.

Qt-free; numbers in µm and seconds. Device limits are given as the setup
declares them: ``maxVelocityUmPerUs`` in µm/µs, ``maxAccelerationUmPerUs2`` in µm/µs².
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from .program import PATH_ANCHOR, ProgramError, ScanProgram, TimelineEvent, Trajectory, validate

#: The pattern id and the version of the plan it reads.
PATTERN_ID = 'regions'
PLAN_VERSION = 1

LINE = 0
MOVE = 1

US_PER_S = 1e6
#: Points at which a move's speed and acceleration are checked (and the
#: margin kept below each limit, for what those points miss).
_CHECK_POINTS = 257
_MARGIN = 0.98


class RegionPlanError(ProgramError):
    """A mask, its geometry or the limits do not allow a regions path."""


# ---------------------------------------------------------------------------
# Moves: quintics with zero end acceleration
# ---------------------------------------------------------------------------

_S = np.linspace(0.0, 1.0, _CHECK_POINTS)


def _basis(s):
    """Quintic Hermite basis for (p0, T·v0, p1, T·v1), zero end acceleration:
    position, d/ds and d²/ds² at ``s``."""
    s2, s3, s4, s5 = s * s, s ** 3, s ** 4, s ** 5
    pos = np.stack([1 - 10 * s3 + 15 * s4 - 6 * s5,
                    s - 6 * s3 + 8 * s4 - 3 * s5,
                    10 * s3 - 15 * s4 + 6 * s5,
                    -4 * s3 + 7 * s4 - 3 * s5])
    vel = np.stack([-30 * s2 + 60 * s3 - 30 * s4,
                    1 - 18 * s2 + 32 * s3 - 15 * s4,
                    30 * s2 - 60 * s3 + 30 * s4,
                    -12 * s2 + 28 * s3 - 15 * s4])
    acc = np.stack([-60 * s + 180 * s2 - 120 * s3,
                    -36 * s + 96 * s2 - 60 * s3,
                    60 * s - 180 * s2 + 120 * s3,
                    -24 * s + 84 * s2 - 60 * s3])
    return pos, vel, acc


_POS, _VEL, _ACC = _basis(_S)


def move_positions(s, p0, v0, p1, v1, duration):
    """Positions of a move at fractions ``s`` of its ``duration`` (any axis)."""
    pos, _, _ = _basis(np.asarray(s, dtype=float))
    return pos[0] * p0 + pos[1] * duration * v0 + pos[2] * p1 + pos[3] * duration * v1


def _move_peaks(p0, v0, p1, v1, duration):
    """The largest |velocity| and |acceleration| of a move, per axis."""
    coef = np.stack([p0, duration * v0, p1, duration * v1])        # (4, axes)
    vel = np.abs(_VEL.T @ coef).max(axis=0) / duration
    acc = np.abs(_ACC.T @ coef).max(axis=0) / duration ** 2
    return vel, acc


def _bang_bang(d, v0, v1, a, v_max):
    """The time-optimal move of a double integrator (|acc| <= a, |vel| <=
    v_max) over ``d`` from speed v0 to v1: a lower bound for any move."""
    best = math.inf
    for sign in (1.0, -1.0):
        dd, a0, a1 = sign * d, sign * v0, sign * v1
        peak2 = a * dd + 0.5 * (a0 * a0 + a1 * a1)
        if peak2 < 0:
            continue
        peak = math.sqrt(peak2)
        if peak < a0 - 1e-12 or peak < a1 - 1e-12:
            continue
        if peak <= v_max:
            t = (2 * peak - a0 - a1) / a
        else:
            accel_dist = (v_max * v_max - a0 * a0) / (2 * a) + (v_max * v_max - a1 * a1) / (2 * a)
            t = (2 * v_max - a0 - a1) / a + (dd - accel_dist) / v_max
        best = min(best, t)
    return best


def _lower_bound(p0, v0, p1, v1, v_max, a_max):
    return max(_bang_bang(float(p1[i] - p0[i]), float(v0[i]), float(v1[i]),
                          float(a_max[i]), float(v_max[i])) for i in range(len(p0)))


def move_windows(p0, v0, p1, v1, dwell_s, v_max, a_max, max_windows=10_000_000) -> int:
    """The fewest whole windows of ``dwell_s`` in which a move from (p0, v0)
    to (p1, v1) stays within ``v_max`` and ``a_max`` (µm/s, µm/s²) on every
    axis. Searches up from the time-optimal bound: no move can be shorter."""
    p0, v0, p1, v1 = (np.asarray(x, dtype=float) for x in (p0, v0, p1, v1))
    v_lim = np.asarray(v_max, dtype=float) * _MARGIN
    a_lim = np.asarray(a_max, dtype=float) * _MARGIN

    def fits(n):
        vel, acc = _move_peaks(p0, v0, p1, v1, n * dwell_s)
        return bool(np.all(vel <= v_lim) and np.all(acc <= a_lim))

    lo = max(1, int(math.ceil(_lower_bound(p0, v0, p1, v1, v_lim, a_lim) / dwell_s - 1e-9)))
    if fits(lo):
        return lo
    # grow until it fits, then bisect back to the fewest windows that fit
    step, n = 1, lo
    while not fits(n):
        lo = n
        n = lo + step
        step *= 2
        if n > max_windows:
            raise RegionPlanError('A move between lines cannot be made within the devices\' '
                                  'limits: check maxVelocityUmPerUs and maxAccelerationUmPerUs2.')
    hi = n
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if fits(mid):
            hi = mid
        else:
            lo = mid
    return hi


# ---------------------------------------------------------------------------
# Lines of one region
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Line:
    start: Tuple[float, float]       # µm, where the line starts (half a pixel before)
    velocity: Tuple[float, float]    # µm/s
    windows: int                     # pixels on the line


def _region_lines(region: np.ndarray, rows: np.ndarray, cols: np.ndarray, fast: str,
                  first_um, pixel_um, speed, flip: bool, first_dir: int) -> List[_Line]:
    """The serpentine of a region (boolean sub-mask with its row and column
    indices in the field) with its fast axis ``fast`` ('x' or 'y')."""
    lines = []
    sub = region if fast == 'x' else region.T
    slow_index = rows if fast == 'x' else cols
    fast_index = cols if fast == 'x' else rows
    order = range(sub.shape[0] - 1, -1, -1) if flip else range(sub.shape[0])
    direction = first_dir
    fx, fy = first_um
    for k in order:
        hits = np.nonzero(sub[k])[0]
        if not hits.size:
            continue
        a, b = int(fast_index[hits[0]]), int(fast_index[hits[-1]])
        slow = int(slow_index[k])
        lo, hi = a - 0.5, b + 0.5                   # in pixels, the line's ends
        begin = lo if direction > 0 else hi
        if fast == 'x':
            start = (fx + begin * pixel_um, fy + slow * pixel_um)
            velocity = (direction * speed, 0.0)
        else:
            start = (fx + slow * pixel_um, fy + begin * pixel_um)
            velocity = (0.0, direction * speed)
        lines.append(_Line(start, velocity, b - a + 1))
        direction = -direction
    return lines


def _line_end(line: _Line, dwell_s):
    t = line.windows * dwell_s
    return (line.start[0] + line.velocity[0] * t, line.start[1] + line.velocity[1] * t)


def _chain_windows(lines: Sequence[_Line], dwell_s, v_max, a_max) -> Tuple[int, List[int]]:
    moves = [move_windows(_line_end(a, dwell_s), a.velocity, b.start, b.velocity,
                          dwell_s, v_max, a_max) for a, b in zip(lines, lines[1:])]
    return sum(line.windows for line in lines) + sum(moves), moves


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------

@dataclass
class RegionPlan:
    """A planned regions path: its segments (in whole windows), the field it
    is gridded on, and what a person wants to know about it."""
    kind: np.ndarray            # LINE or MOVE per segment
    first_window: np.ndarray    # each segment's first window
    windows: np.ndarray         # each segment's length in windows
    p0: np.ndarray              # (segments, 2) µm
    v0: np.ndarray              # (segments, 2) µm/s
    p1: np.ndarray
    v1: np.ndarray
    dwell_s: float
    field_first_um: Tuple[float, float]
    field_shape: Tuple[int, int]          # (columns, rows): the grid's shape, x first
    pixel_um: float
    summary: Dict[str, object]

    @property
    def total_windows(self) -> int:
        return int(self.first_window[-1] + self.windows[-1]) if len(self.windows) else 0

    @property
    def duration_s(self) -> float:
        return self.total_windows * self.dwell_s

    def line_intervals_s(self) -> List[Tuple[float, float]]:
        """When each line is scanned (s from the path's start)."""
        return [(float(f * self.dwell_s), float((f + n) * self.dwell_s))
                for k, f, n in zip(self.kind, self.first_window, self.windows) if k == LINE]

    def as_params(self) -> Dict[str, object]:
        """The ``regions`` pattern's params: the plan itself."""
        return {
            'version': PLAN_VERSION,
            'dwell_s': self.dwell_s,
            'pixel_um': self.pixel_um,
            'field': {'first_um': list(self.field_first_um), 'shape': list(self.field_shape)},
            'segments': {
                'kind': self.kind.astype(int).tolist(),
                'first_window': self.first_window.astype(int).tolist(),
                'windows': self.windows.astype(int).tolist(),
                'p0': self.p0.tolist(), 'v0': self.v0.tolist(),
                'p1': self.p1.tolist(), 'v1': self.v1.tolist(),
            },
            'summary': dict(self.summary),
        }


def _limits_per_axis(limits: Mapping[str, Mapping], devices) -> Tuple[np.ndarray, np.ndarray]:
    v, a = [], []
    for device in devices:
        props = limits.get(device) or {}
        if props.get('maxVelocityUmPerUs') is None or props.get('maxAccelerationUmPerUs2') is None:
            raise RegionPlanError(f'{device} declares no maxVelocityUmPerUs and maxAccelerationUmPerUs2: a regions path '
                                  'is not planned on limits nobody gave.')
        v.append(float(props['maxVelocityUmPerUs']) * US_PER_S)
        a.append(float(props['maxAccelerationUmPerUs2']) * US_PER_S ** 2)
    return np.array(v), np.array(a)


def plan_regions(mask, *, first_um, pixel_um, dwell_s, devices=('X', 'Y'),
                 limits: Mapping[str, Mapping], fast_axis: str = 'auto',
                 min_pixels: int = 1, connectivity: int = 8,
                 bounds_um: Optional[Mapping[str, Sequence[float]]] = None) -> RegionPlan:
    """Plan one path over the regions of ``mask``.

    ``mask``: a 2-D boolean array, rows along the second device (y), columns
    along the first (x); pixel (0, 0) is centred at ``first_um``. Regions are
    its connected components (``connectivity`` 4 or 8); a region with fewer
    than ``min_pixels`` pixels is left out. ``fast_axis``: 'auto' (each
    region along its longer side), 'x' or 'y'. ``limits``: per device,
    ``maxVelocityUmPerUs`` (µm/µs) and ``maxAccelerationUmPerUs2`` (µm/µs²). ``bounds_um``: per device,
    the (min, max) the path may reach -- turnarounds overshoot the field by
    about speed² / maxAccelerationUmPerUs2 -- refused when it would go beyond."""
    from scipy import ndimage

    mask = np.asarray(mask, dtype=bool)
    if mask.ndim != 2:
        raise RegionPlanError(f'A regions mask is 2-D, not {mask.ndim}-D.')
    if fast_axis not in ('auto', 'x', 'y'):
        raise RegionPlanError(f"fast_axis is 'auto', 'x' or 'y', not {fast_axis!r}.")
    dwell_s, pixel_um = float(dwell_s), float(pixel_um)
    if not (dwell_s > 0 and pixel_um > 0 and math.isfinite(dwell_s) and math.isfinite(pixel_um)):
        raise RegionPlanError('The dwell time and the pixel size must be positive.')
    v_max, a_max = _limits_per_axis(limits, devices)
    speed = pixel_um / dwell_s
    if np.any(speed > v_max * _MARGIN):
        raise RegionPlanError(
            f'A line runs at {speed / US_PER_S:.4g} µm/µs (pixel / dwell), above a maxVelocityUmPerUs of '
            f'{v_max.min() / US_PER_S:g} µm/µs: lengthen the dwell or shrink the pixel.')
    structure = np.ones((3, 3), bool) if connectivity == 8 else None
    labels, count = ndimage.label(mask, structure=structure)
    regions = []
    for index, box in enumerate(ndimage.find_objects(labels), start=1):
        region = labels[box] == index
        if region.sum() < int(min_pixels):
            continue
        rows = np.arange(box[0].start, box[0].stop)
        cols = np.arange(box[1].start, box[1].stop)
        regions.append((region, rows, cols))
    if not regions:
        raise RegionPlanError('The mask has no region to scan.')

    # Per region: its fast axis (the quicker serpentine), then four ways in.
    variants, chosen_axis = [], []
    for region, rows, cols in regions:
        axes = ('x', 'y') if fast_axis == 'auto' else (fast_axis,)
        best = None
        for fast in axes:
            lines = _region_lines(region, rows, cols, fast, first_um, pixel_um, speed, False, 1)
            total, _ = _chain_windows(lines, dwell_s, v_max, a_max)
            if best is None or total < best[0]:
                best = (total, fast)
        fast = best[1]
        chosen_axis.append(fast)
        variants.append([_region_lines(region, rows, cols, fast, first_um, pixel_um, speed,
                                       flip, d) for flip in (False, True) for d in (1, -1)])

    # Visit order: from the field's corner, the region whose way in is
    # nearest in time next, by the time-optimal bound (cheap, and only an order).
    corner = (float(first_um[0]), float(first_um[1]))
    position, velocity = corner, (0.0, 0.0)
    left = list(range(len(variants)))
    route: List[List[_Line]] = []
    route_axes: List[str] = []
    while left:
        best = None
        for r in left:
            for lines in variants[r]:
                bound = _lower_bound(position, velocity, lines[0].start, lines[0].velocity,
                                     v_max, a_max)
                if best is None or bound < best[0]:
                    best = (bound, r, lines)
        _, r, lines = best
        left.remove(r)
        route.append(lines)
        route_axes.append(chosen_axis[r])
        position, velocity = _line_end(lines[-1], dwell_s), lines[-1].velocity

    # Segments in whole windows: line, move, line, ...
    kind, first, windows, p0, v0, p1, v1 = [], [], [], [], [], [], []
    at = 0
    previous: Optional[_Line] = None
    lines_total = 0
    for lines in route:
        for line in lines:
            if previous is not None:
                start, vel = _line_end(previous, dwell_s), previous.velocity
                n = move_windows(start, vel, line.start, line.velocity, dwell_s, v_max, a_max)
                kind.append(MOVE); first.append(at); windows.append(n)
                p0.append(start); v0.append(vel); p1.append(line.start); v1.append(line.velocity)
                at += n
            kind.append(LINE); first.append(at); windows.append(line.windows)
            p0.append(line.start); v0.append(line.velocity)
            p1.append(_line_end(line, dwell_s)); v1.append(line.velocity)
            at += line.windows
            lines_total += 1
            previous = line
    kind = np.array(kind, dtype=np.int8)
    windows = np.array(windows, dtype=np.int64)
    p0a, v0a, p1a, v1a = (np.array(x, dtype=float) for x in (p0, v0, p1, v1))
    # Every pixel a line measures, once (row spans of a concave region and
    # touching regions may cover a pixel twice, or pixels outside the mask).
    scanned_mask = np.zeros(mask.shape, bool)
    for k in np.nonzero(kind == LINE)[0]:
        centres = (p0a[k][None, :] + v0a[k][None, :] * dwell_s * (np.arange(windows[k])[:, None] + 0.5)
                   - np.asarray(first_um, dtype=float)[None, :]) / pixel_um
        cols, rows_ = np.rint(centres[:, 0]).astype(int), np.rint(centres[:, 1]).astype(int)
        scanned_mask[rows_, cols] = True
    scanned = int(windows[kind == LINE].sum())
    # How far the path reaches: lines are straight; moves are sampled.
    reach = np.vstack([p0a, p1a])
    moving = np.nonzero(kind == MOVE)[0]
    if moving.size:
        coef = np.stack([p0a[moving], (windows[moving] * dwell_s)[:, None] * v0a[moving],
                         p1a[moving], (windows[moving] * dwell_s)[:, None] * v1a[moving]])
        positions = np.einsum('bs,bma->sma', _POS, coef)          # (samples, moves, axes)
        reach = np.vstack([reach, positions.min(axis=0), positions.max(axis=0)])
    extent = {d: [float(reach[:, i].min()), float(reach[:, i].max())] for i, d in enumerate(devices)}
    if bounds_um:
        beyond = []
        for i, device in enumerate(devices):
            if device not in bounds_um:
                continue
            lo, hi = (float(v) for v in bounds_um[device])
            if extent[device][0] < lo or extent[device][1] > hi:
                beyond.append(f'{device} would reach {extent[device][0]:.3g} to '
                              f'{extent[device][1]:.3g} µm, beyond its {lo:g} to {hi:g} µm')
        if beyond:
            raise RegionPlanError(
                'The path turns around beyond what the scanners may reach: ' + '; '.join(beyond)
                + '. Each turnaround overshoots a line end by about speed² / maxAccelerationUmPerUs2: move the '
                'field away from the edge, scan a smaller field, or lengthen the dwell.')
    summary = {
        'regions': len(route),
        'lines': lines_total,
        'pixels_in_mask': int(mask.sum()),
        'pixels_scanned': int(scanned_mask.sum()),
        'line_windows': scanned,
        'field_pixels': int(mask.size),
        'scan_fraction': int(scanned_mask.sum()) / mask.size,
        'measured_fraction_of_time': scanned / max(at, 1),
        'duration_s': at * dwell_s,
        'path_extent_um': extent,
        'fast_axis_requested': fast_axis,
        'fast_axes': list(route_axes),
        'dwell_s': dwell_s,
        'pixel_um': pixel_um,
        'limits': {d: {'maxVelocityUmPerUs': float(v_max[i] / US_PER_S), 'maxAccelerationUmPerUs2': float(a_max[i] / US_PER_S ** 2)}
                   for i, d in enumerate(devices)},
    }
    return RegionPlan(kind, np.array(first, dtype=np.int64), windows, p0a, v0a, p1a, v1a,
                      dwell_s, (float(first_um[0]), float(first_um[1])),
                      (int(mask.shape[1]), int(mask.shape[0])), pixel_um, summary)


def plan_raster(shape, *, first_um, pixel_um, dwell_s, devices=('X', 'Y'),
                limits: Mapping[str, Mapping], fast_axis: str = 'x',
                bounds_um: Optional[Mapping[str, Sequence[float]]] = None) -> RegionPlan:
    """A bidirectional raster of the whole field ``shape`` (rows, columns):
    the regions plan of a full mask -- lines in alternate directions, each
    window on its pixel, smooth turnarounds within the scanners' limits and
    no flyback."""
    rows, cols = (int(n) for n in shape)
    if rows < 1 or cols < 1:
        raise RegionPlanError(f'A raster needs at least one row and one column, not {shape}.')
    if fast_axis not in ('x', 'y'):
        raise RegionPlanError(f"A raster's fast axis is 'x' or 'y', not {fast_axis!r}.")
    return plan_regions(np.ones((rows, cols), bool), first_um=first_um, pixel_um=pixel_um,
                        dwell_s=dwell_s, devices=devices, limits=limits, fast_axis=fast_axis,
                        bounds_um=bounds_um)


# ---------------------------------------------------------------------------
# The pattern
# ---------------------------------------------------------------------------

def _plan_arrays(params):
    if int(params.get('version', 0)) != PLAN_VERSION:
        raise ProgramError(f'A regions plan of version {params.get("version")!r} cannot be read '
                           f'(this ImSwitch reads version {PLAN_VERSION}).')
    seg = params['segments']
    return (np.asarray(seg['kind'], dtype=np.int8), np.asarray(seg['first_window'], dtype=np.int64),
            np.asarray(seg['windows'], dtype=np.int64), np.asarray(seg['p0'], dtype=float),
            np.asarray(seg['v0'], dtype=float), np.asarray(seg['p1'], dtype=float),
            np.asarray(seg['v1'], dtype=float), float(params['dwell_s']))


def _plan_duration(params):
    seg = params['segments']
    return float(int(seg['first_window'][-1]) + int(seg['windows'][-1])) * float(params['dwell_s'])


def _duration_problem(params, duration):
    total = _plan_duration(params)
    if abs(float(duration) - total) > 1e-9 * max(total, 1e-6):
        return (f'This regions plan lasts {total:.9g} s; the trajectory\'s time on the path is '
                f'{float(duration):.9g} s. Plan it again rather than stretch it: the line speed '
                'sets the dwell.')
    return None


def _segment_at(params, t, duration):
    kind, first, windows, p0, v0, p1, v1, dwell = _plan_arrays(params)
    problem = _duration_problem(params, duration)
    if problem:
        raise ProgramError(problem)
    t = np.asarray(t, dtype=float)
    index = np.clip(np.searchsorted(first * dwell, t, side='right') - 1, 0, len(kind) - 1)
    return index, (kind, first, windows, p0, v0, p1, v1, dwell)


def _regions_path(params, t, duration):
    index, (kind, first, windows, p0, v0, p1, v1, dwell) = _segment_at(params, t, duration)
    t = np.asarray(t, dtype=float)
    local = t - first[index] * dwell
    length = windows[index] * dwell
    out = p0[index] + v0[index] * local[:, None]                   # lines (and a fallback)
    moving = kind[index] == MOVE
    if np.any(moving):
        s = np.clip(local[moving] / length[moving], 0.0, 1.0)[:, None]
        out[moving] = move_positions(s, p0[index][moving], v0[index][moving],
                                     p1[index][moving], v1[index][moving], length[moving][:, None])
    return out.T


def _regions_active(params, t, duration):
    index, (kind, first, windows, *_rest, dwell) = _segment_at(params, t, duration)
    t = np.asarray(t, dtype=float)
    # nothing after the plan's last window is measured
    return (kind[index] == LINE) & (t < (first[-1] + windows[-1]) * dwell)


def _regions_check(trajectory, step_s):
    """A regions plan runs only as planned: its dwell is the measurement
    window, its pixel the grid's, its duration its own."""
    params = trajectory.params
    problems = []
    try:
        _plan_arrays(params)
    except (KeyError, TypeError, ValueError) as error:
        return [f'The regions plan cannot be read: {error}.']
    dwell, pixel = float(params['dwell_s']), float(params['pixel_um'])
    if abs(float(step_s) - dwell) > 1e-9 * dwell:
        problems.append(f'The measurement window is {float(step_s):.6g} s, but this regions plan '
                        f'was made for a dwell of {dwell:.6g} s: its lines would not fall on '
                        'pixels. Plan it again with the new dwell.')
    if abs(float(trajectory.pixel_um) - pixel) > 1e-9 * pixel:
        problems.append(f'The grid pixel is {float(trajectory.pixel_um):g} µm, but this regions '
                        f'plan was made on {pixel:g} µm pixels. Plan it again with the new pixel.')
    problem = _duration_problem(params, trajectory.duration_s)
    if problem:
        problems.append(problem)
    return problems


def _regions_extent(params):
    field = params['field']
    return tuple(float(v) for v in field['first_um']), tuple(int(n) for n in field['shape'])


def region_scan_program(plan: RegionPlan, *, x_device, y_device, approach_s,
                        laser: Optional[str] = None,
                        record_measurements: bool = False) -> ScanProgram:
    """The Expert scan program that runs ``plan``: the ``regions`` trajectory,
    measured in windows of the plan's dwell on the plan's pixel, ``laser`` (if
    any) switched on for each line only and off during every move."""
    duration = plan.duration_s
    events = tuple(TimelineEvent(str(laser), 'ttl', start, end, anchor=PATH_ANCHOR)
                   for start, end in plan.line_intervals_s()) if laser else ()
    return validate(ScanProgram(
        loops=(), drives=(), step_s=plan.dwell_s, timeline=events,
        trajectory=Trajectory((str(x_device), str(y_device)), PATTERN_ID, plan.as_params(),
                              duration, float(approach_s), plan.pixel_um,
                              bool(record_measurements)),
        timing_policy='strict-v1'))


def regions_pattern():
    from .trajectory import Pattern
    return Pattern(PATTERN_ID, 'Regions (from a mask)', 2, (), _regions_path,
                   active=_regions_active, extent=_regions_extent, made_by_form=False,
                   check=_regions_check)


__all__ = ['LINE', 'MOVE', 'PATTERN_ID', 'RegionPlan', 'RegionPlanError', 'move_positions',
           'move_windows', 'plan_raster', 'plan_regions', 'region_scan_program', 'regions_pattern']


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
