"""Distance per drive unit of a positioner, measured with a camera.

Move a positioner by known steps, take an image after each, and measure how
far the image moved (phase correlation to a fraction of a pixel) in
micrometres with the camera's calibrated pixel size. The slope through the
origin of *moved distance against commanded distance* is the factor by which
the positioner's configured conversion (µm per volt for NI-DAQ positioners)
is off; the new conversion is the old one times that factor.

Cannot work, and is refused by the caller, when the image is itself built by
scanning that same positioner (a point-scanning detector): the pixel size is
then derived from the positioner's own scale.

Qt-free and hardware-free; numpy / scipy / scikit-image only.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import numpy as np

#: Below this correlation between the moved image and the shifted reference
#: the shift is not trusted (empty field, blur, the sample moved by itself).
MIN_CORRELATION = 0.5


class PositionerScaleError(ValueError):
    """The images or steps cannot give a scale."""


def measure_shift(reference, moved, *, upsample: int = 20) -> Tuple[float, float, float]:
    """``(dy, dx, correlation)``: how far ``moved`` is displaced from
    ``reference`` in pixels (rows, columns; positive = content moved to higher
    index), and the correlation of the two once aligned."""
    from scipy import ndimage
    from skimage.registration import phase_cross_correlation

    ref = np.asarray(reference, dtype=float)
    mov = np.asarray(moved, dtype=float)
    if ref.ndim != 2 or ref.shape != mov.shape:
        raise PositionerScaleError('the images must be 2D and of the same size')
    if ref.std() < 1e-9 or mov.std() < 1e-9:
        raise PositionerScaleError('an image is uniform: there is nothing to track')
    shift, _, _ = phase_cross_correlation(ref, mov, upsample_factor=upsample,
                                          normalization=None)
    # phase_cross_correlation returns the shift that registers ``moved`` onto
    # ``reference``; the content moved by the opposite.
    dy, dx = -float(shift[0]), -float(shift[1])
    back = ndimage.shift(mov, (-dy, -dx), order=1, mode='constant', cval=float(mov.mean()))
    h, w = ref.shape
    my, mx = int(math.ceil(abs(dy))) + 2, int(math.ceil(abs(dx))) + 2
    a = ref[my:h - my, mx:w - mx].ravel()
    b = back[my:h - my, mx:w - mx].ravel()
    if a.size < 16 or a.std() < 1e-9 or b.std() < 1e-9:
        raise PositionerScaleError('the step moved the image out of view; use a smaller step')
    return dy, dx, float(np.corrcoef(a, b)[0, 1])


@dataclass
class ScaleFit:
    factor: float                  # measured distance / commanded distance
    direction_deg: float           # image direction of the +axis, 0 = +x (right), 90 = +y (down)
    rms_um: float                  # residual of the fit
    linearity: float               # 1 - residual variance / variance of the distances
    n: int
    min_correlation: float
    steps_um: List[float] = field(default_factory=list)
    moved_um: List[float] = field(default_factory=list)


def fit_scale(commanded_um: Sequence[float], shifts_px: Sequence[Sequence[float]],
              correlations: Sequence[float], pixel_um: float, *,
              min_correlation: float = MIN_CORRELATION) -> ScaleFit:
    """Slope of moved distance against commanded distance, through the origin.

    ``shifts_px`` are (dy, dx) per step. The direction of motion in the image
    is the principal axis of the shifts; distances are their projection on it.
    """
    c = np.asarray(commanded_um, dtype=float)
    s = np.asarray(shifts_px, dtype=float).reshape(-1, 2)
    corr = np.asarray(correlations, dtype=float)
    if len(c) < 2 or len(c) != len(s) or len(c) != len(corr):
        raise PositionerScaleError('need at least two steps')
    if not np.all(np.isfinite(s)) or pixel_um <= 0:
        raise PositionerScaleError('unusable shifts or pixel size')
    if np.any(corr < min_correlation):
        raise PositionerScaleError(
            f'the image did not stay recognisable after a step (correlation '
            f'{corr.min():.2f}, needs {min_correlation:g}); use a sample with structure '
            f'and smaller steps')
    # direction (dx, dy) of motion for a positive command, via the signed data
    xy = np.column_stack([s[:, 1], s[:, 0]]) * pixel_um
    # signed principal direction through the origin, oriented along +command
    _, _, vt = np.linalg.svd(xy * np.sign(c)[:, None], full_matrices=False)
    direction = vt[0]
    if float(np.dot(direction, (xy * np.sign(c)[:, None]).sum(axis=0))) < 0:
        direction = -direction
    moved = xy @ direction
    denom = float(np.dot(c, c))
    if denom <= 0:
        raise PositionerScaleError('no step was commanded')
    factor = float(np.dot(c, moved) / denom)
    if not math.isfinite(factor) or factor <= 0:
        raise PositionerScaleError(
            f'the image moved against the command or not at all (factor {factor:g})')
    resid = moved - factor * c
    var = float(np.var(moved)) or 1e-12
    return ScaleFit(factor=factor, direction_deg=math.degrees(math.atan2(direction[1], direction[0])),
                    rms_um=float(np.sqrt(np.mean(resid ** 2))),
                    linearity=float(1.0 - np.var(resid) / var), n=len(c),
                    min_correlation=float(corr.min()), steps_um=[float(x) for x in c],
                    moved_um=[float(x) for x in moved])


@dataclass
class PositionerScaleResult:
    positioner: str
    axis: str
    detector: str
    pixel_um: float
    old_conversion: Optional[float]
    new_conversion: Optional[float]
    fit: ScaleFit
    created: str = ''

    def describe(self) -> str:
        change = ''
        if self.old_conversion:
            change = (f'; conversion {self.old_conversion:g} → {self.new_conversion:g} '
                      f'({(self.fit.factor - 1) * 100:+.1f} %)')
        return (f'{self.positioner} {self.axis}: image moves {self.fit.factor:.3f} × the '
                f'commanded distance, linear to {self.fit.rms_um:.3f} µm rms{change}')


def save_result(result: PositionerScaleResult, root) -> Path:
    folder = Path(root) / 'positioner_scale'
    folder.mkdir(parents=True, exist_ok=True)
    stamp = (result.created or 'now').replace(':', '').replace('-', '')[:15]
    path = folder / f'{result.positioner}_{result.axis}_{stamp}.json'.replace(' ', '_')
    fd, tmp = tempfile.mkstemp(dir=folder, suffix='.tmp')
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        json.dump(asdict(result), fh, indent=1)
    os.replace(tmp, path)
    return path


def write_conversion_to_setup(setup_path, positioner: str, value: float) -> None:
    """Set ``managerProperties.conversionFactor`` of one positioner in the
    setup file on disk (the file only: nothing else the session holds)."""
    path = Path(setup_path)
    with open(path, 'r', encoding='utf-8') as fh:
        data = json.load(fh)
    entry = (data.get('positioners') or {}).get(positioner)
    if entry is None:
        raise KeyError(f'the setup file has no positioner {positioner!r}')
    props = entry.get('managerProperties')
    if props is None or 'conversionFactor' not in props:
        raise KeyError(f'positioner {positioner!r} has no conversionFactor to update')
    props['conversionFactor'] = float(value)
    descriptor, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp',
                                             dir=str(path.parent))
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(data, indent=4))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
