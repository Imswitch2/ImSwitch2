"""Stage tilt calibration from a few manually focused XYZ positions.

The user moves to a place on the sample, focuses by hand and records the
stage X/Y and the Z positioner's position; a plane is fitted through the
recorded points. The saved ``tilt_fit.json`` has the same version 1 format as
a Focus Lock recording (``stage_tilt_calibration``), so tiling's **Apply**
loads it through the same gates and limits. Nothing here moves hardware, and
this module has no Qt dependency.

Frame: X, Y are the tiling XY positioner's absolute positions and Z is the Z
positioner's ``get_abs('Z')``, all in micrometres. Apply only uses the two
slopes, relative to the Z at the start of a run.
"""

from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .stage_tilt_calibration import GATE_MIN_POINTS, fit_plane

#: Points closer than this in XY are the same place: a second reading there
#: adds no information about the slopes and is most often a double click.
SAME_PLACE_UM = 0.5

MEASUREMENT_FIELDS = ('point', 'stage_x_um', 'stage_y_um', 'z_um', 'timestamp_utc')


@dataclass(frozen=True)
class ManualTiltPoint:
    x_um: float
    y_um: float
    z_um: float
    timestamp_utc: str


def _finite(value, label) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f'Invalid {label}: {value!r}') from error
    if not math.isfinite(number):
        raise ValueError(f'Nonfinite {label}: {value!r}')
    return number


class ManualTiltPoints:
    """The recorded points of one manual calibration, and their plane."""

    def __init__(self):
        self._points: list[ManualTiltPoint] = []

    def __len__(self) -> int:
        return len(self._points)

    @property
    def points(self) -> tuple:
        return tuple(self._points)

    def add(self, x_um, y_um, z_um) -> ManualTiltPoint:
        """Record one focused position; a refusal leaves the list unchanged."""
        point = ManualTiltPoint(
            _finite(x_um, 'stage X'), _finite(y_um, 'stage Y'), _finite(z_um, 'Z'),
            datetime.now(timezone.utc).isoformat(),
        )
        for number, other in enumerate(self._points, start=1):
            if math.hypot(point.x_um - other.x_um, point.y_um - other.y_um) < SAME_PLACE_UM:
                raise ValueError(
                    f'Point {number} is already at this XY position '
                    f'({other.x_um:.1f}, {other.y_um:.1f}) µm. Move the stage, or '
                    'remove that point first.')
        self._points.append(point)
        return point

    def remove(self, index: int) -> None:
        if not 0 <= int(index) < len(self._points):
            raise IndexError(f'No recorded point {int(index) + 1}')
        del self._points[int(index)]

    def clear(self) -> None:
        self._points.clear()

    def _samples(self) -> list:
        return [{'tile_index': number, 'stage_x_um': p.x_um, 'stage_y_um': p.y_um,
                 'focus_z_um': p.z_um, 'valid_for_fit': True}
                for number, p in enumerate(self._points, start=1)]

    def fit(self):
        """The shared plane fit (outlier rule and quality gate included), or
        ``None`` with fewer than three points or points on one line."""
        return fit_plane(self._samples())

    def residuals_um(self, model=None) -> list:
        """Measured minus fitted Z per point (empty without a plane)."""
        model = self.fit() if model is None else model
        if model is None:
            return []
        return [p.z_um - plane_z(model, p.x_um, p.y_um) for p in self._points]

    def problem(self, model=None) -> str:
        """Why these points cannot be saved as a calibration (empty: they can).

        The same conditions tiling's Apply checks when it loads the file, so
        nothing is saved that Apply would then refuse."""
        count = len(self._points)
        if count < GATE_MIN_POINTS:
            return (f'{count} point{"" if count == 1 else "s"} recorded; a plane needs '
                    f'at least {GATE_MIN_POINTS} (5 recommended: the corners and '
                    'the centre of the area to tile).')
        model = self.fit() if model is None else model
        if model is None:
            return ('The points lie on one line in XY, so the tilt across that '
                    'line is unknown. Add a point off the line.')
        if model['n_fit_points'] < GATE_MIN_POINTS:
            return (f'Only {model["n_fit_points"]} points fit the plane; at least '
                    f'{GATE_MIN_POINTS} are needed.')
        gate = model['quality_gate']
        if not gate['passed']:
            return ('The points do not lie on a plane well enough: '
                    + '; '.join(gate['reasons']) + '. Re-focus or remove the worst point.')
        return ''

    def save(self, folder, *, focus_positioner: str, xy_positioner: str,
             setup_file_name: str = '') -> Path:
        """Write ``tilt_measurements.csv``, ``tilt_fit.json`` and
        ``tilt_fit.png`` into ``folder``; return the path of the JSON."""
        if not focus_positioner or not xy_positioner:
            raise ValueError('A calibration must name its XY and Z positioners')
        model = self.fit()
        problem = self.problem(model)
        if problem:
            raise ValueError(problem)
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / 'tilt_measurements.csv').open(
                'w', newline='', encoding='utf-8') as handle:
            writer = csv.writer(handle)
            writer.writerow(MEASUREMENT_FIELDS)
            for number, p in enumerate(self._points, start=1):
                writer.writerow((number, p.x_um, p.y_um, p.z_um, p.timestamp_utc))
        bounds = model['valid_xy_bounds_um']
        result = {
            'version': 1,
            'source': 'manual_points',
            'focus_positioner': str(focus_positioner),
            'setup_file_name': str(setup_file_name or ''),
            'xy_positioner': str(xy_positioner),
            'n_requested_tiles': len(self._points),
            'z_source': 'positioner_get_abs_software_command_or_physical_readback',
            'bidirectional': False,
            'calibration_only': True,
            'sampling_grid_xy': None,
            'area_span_um': [bounds['x'][1] - bounds['x'][0],
                             bounds['y'][1] - bounds['y'][0]],
            'xy_source': 'stage_position_when_each_point_was_recorded',
            'created_utc': datetime.now(timezone.utc).isoformat(),
            'completed': True,
            'n_recorded_tiles': len(self._points),
            'n_valid_tiles': len(self._points),
            'rejected_tiles': [],
            'points': [{'point': number, 'stage_x_um': p.x_um, 'stage_y_um': p.y_um,
                        'z_um': p.z_um, 'timestamp_utc': p.timestamp_utc}
                       for number, p in enumerate(self._points, start=1)],
            'fit': model,
            'fit_status': 'ok',
        }
        path = folder / 'tilt_fit.json'

        def write():
            path.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n',
                            encoding='utf-8')

        try:
            (folder / 'tilt_fit.png').write_bytes(
                points_and_plane_png(self._points, model))
        except (ImportError, OSError, ValueError) as error:
            # The picture is a convenience; the calibration is the JSON.
            result['plot_error'] = f'{type(error).__name__}: {error}'
        write()
        return path


def plane_z(model: dict, x_um: float, y_um: float) -> float:
    """Z of a ``fit_plane`` model at an absolute stage XY (µm)."""
    x0, y0 = model['reference_xy_um']
    return (model['z0_um'] + model['slope_x_um_per_um'] * (float(x_um) - x0)
            + model['slope_y_um_per_um'] * (float(y_um) - y0))


def points_and_plane_png(points, model=None, *, width_px: int = 980,
                         height_px: int = 420) -> bytes:
    """Picture of the recorded points and, when there is one, the fitted plane.

    Left: the points in 3-D with the plane over their XY bounding box and a
    stem from each point to the plane. Right: the same points from above,
    numbered and coloured by their distance from the plane. A point the fit
    rejected as an outlier is drawn as a cross. Rendered off-screen (Agg), so
    it works without a display and from any thread.
    """
    import numpy as np
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    points = list(points)
    dpi = 100
    fig = Figure(figsize=(width_px / dpi, height_px / dpi), dpi=dpi,
                 constrained_layout=True)
    FigureCanvasAgg(fig)
    ax3d = fig.add_subplot(1, 2, 1, projection='3d')
    top = fig.add_subplot(1, 2, 2)
    ax3d.set(xlabel='X (µm)', ylabel='Y (µm)', zlabel='Z (µm)')
    top.set(xlabel='X (µm)', ylabel='Y (µm)')
    top.set_aspect('equal', adjustable='datalim')
    if not points:
        top.set_title('No points recorded yet')
    else:
        x = np.array([p.x_um for p in points], dtype=float)
        y = np.array([p.y_um for p in points], dtype=float)
        z = np.array([p.z_um for p in points], dtype=float)
        numbers = np.arange(1, len(points) + 1)
        if model is None:
            ax3d.scatter(x, y, z, s=40, color='tab:blue', depthshade=False)
            top.scatter(x, y, s=60, color='tab:blue')
            top.set_title(f'{len(points)} point{"" if len(points) == 1 else "s"}, no plane yet')
        else:
            fitted = np.array([plane_z(model, px, py) for px, py in zip(x, y)])
            residual = z - fitted
            outlier = np.isin(numbers, [n for n in model.get('outlier_tile_indices', [])
                                        if n is not None])
            pad_x = max(0.05 * float(np.ptp(x)), 1.0)
            pad_y = max(0.05 * float(np.ptp(y)), 1.0)
            gx, gy = np.meshgrid(
                np.array([x.min() - pad_x, x.max() + pad_x]),
                np.array([y.min() - pad_y, y.max() + pad_y]))
            gz = np.array([[plane_z(model, a, b) for a, b in zip(row_x, row_y)]
                           for row_x, row_y in zip(gx, gy)])
            ax3d.plot_surface(gx, gy, gz, alpha=0.3, color='tab:orange',
                              edgecolor='tab:orange', linewidth=0.6)
            for px, py, pz, pf in zip(x, y, z, fitted):
                ax3d.plot([px, px], [py, py], [pf, pz], color='gray', linewidth=1)
            ax3d.scatter(x[~outlier], y[~outlier], z[~outlier], s=40,
                         color='tab:blue', depthshade=False)
            if outlier.any():
                ax3d.scatter(x[outlier], y[outlier], z[outlier], s=60, marker='x',
                             color='tab:red', depthshade=False)
            ax3d.set_title(
                f'Slopes X {model["slope_x_um_per_um"] * 1000:+.2f}, '
                f'Y {model["slope_y_um_per_um"] * 1000:+.2f} µm/mm', fontsize=10)
            scale = max(float(np.max(np.abs(residual))), 1e-9)
            shown = top.scatter(x[~outlier], y[~outlier], c=residual[~outlier], s=90,
                                cmap='coolwarm', vmin=-scale, vmax=scale,
                                edgecolors='black', linewidths=0.5)
            if outlier.any():
                top.scatter(x[outlier], y[outlier], s=90, marker='x', color='tab:red')
            fig.colorbar(shown, ax=top, label='Measured − plane Z (µm)')
            top.set_title(f'Residuals (RMS {model["rms_residual_um"]:.3g} µm, '
                          f'{model["n_fit_points"]} of {len(points)} points)', fontsize=10)
        for number, px, py in zip(numbers, x, y):
            top.annotate(str(number), (px, py), textcoords='offset points',
                         xytext=(7, 7), fontsize=9)
    buffer = io.BytesIO()
    fig.savefig(buffer, format='png', dpi=dpi)
    fig.clear()
    return buffer.getvalue()
