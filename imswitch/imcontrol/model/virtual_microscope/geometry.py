"""Specimens from geometry: labelled structures drawn from their outlines.

Ground truth is best kept as geometry -- the centre line of a filament, the
axis and radius of a tube -- and labelled when the specimen is built, at the
texel the modality needs: a STED specimen at 10 or 20 nm, a widefield one
coarser, with no blur baked in. Two kinds:

* ``filaments`` -- centre lines (x, y in µm). Labels sit on a shell of
  ``shellRadiusUm`` around the line (an antibody-labelled microtubule's
  23 nm, a vimentin filament's 15 nm), seen in projection
  (``r cos(phi)``), with a few nm of jitter; ``labelsPerUm`` of them per µm
  on average (Poisson), each with a gamma-distributed brightness.
* ``tubes`` -- axes with a radius (x, y, z, r in µm) whose *surface* is
  labelled, as an outer-membrane marker labels a mitochondrion:
  ``labelsPerUm2`` per µm^2 of the union of the tubes of one object (labels
  inside another arm of the same object are dropped, so branches share a
  membrane). The labels keep their height: the specimen gets one plane per
  ``planeSpacingUm``, each a channel at its own z, so a detector sees what
  is in focus sharp and the rest defocused.

Geometry files are NumPy ``.npz``: either one array per filament / arm, or
``points`` (all vertices) with ``lengths`` (vertices per filament). x runs
right and y down from the top-left corner of a field of ``fieldUm``, as in
an image.

The label statistics follow the generators of the shipped samples
(``imswitch/_data/virtual_samples``).
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Mapping, Optional, Sequence, Tuple

import numpy as np

GEOMETRY_KINDS = ('filaments', 'tubes')


def read_paths(file) -> List[np.ndarray]:
    """The polylines of a geometry file (each N x 2 or N x 4, float)."""
    with np.load(Path(file), allow_pickle=False) as data:
        if 'points' in data.files and 'lengths' in data.files:
            points = np.asarray(data['points'], dtype=np.float64)
            ends = np.cumsum(np.asarray(data['lengths'], dtype=np.int64))
            return [p for p in np.split(points, ends[:-1]) if len(p) >= 2]
        return [np.asarray(data[key], dtype=np.float64) for key in data.files
                if np.ndim(data[key]) == 2 and len(data[key]) >= 2]


def object_ids(file) -> Optional[np.ndarray]:
    """Which object each polyline belongs to, when the file says
    (``objects``, or keys ``object_<id>_arm_<k>``)."""
    with np.load(Path(file), allow_pickle=False) as data:
        if 'objects' in data.files:
            return np.asarray(data['objects'], dtype=np.int64)
        keys = [k for k in data.files if np.ndim(data[k]) == 2 and len(data[k]) >= 2]
        if keys and all(k.startswith('object_') and '_arm_' in k for k in keys):
            return np.array([int(k.split('_')[1]) for k in keys])
    return None


def _splat(grid: np.ndarray, x_px: np.ndarray, y_px: np.ndarray, weight: np.ndarray) -> None:
    """Add weights bilinearly at fractional pixel positions (in place)."""
    rows, cols = grid.shape
    c0 = np.floor(x_px).astype(np.int64)
    r0 = np.floor(y_px).astype(np.int64)
    fc, fr = x_px - c0, y_px - r0
    flat = np.zeros(rows * cols)
    for dr, dc, part in ((0, 0, (1 - fr) * (1 - fc)), (0, 1, (1 - fr) * fc),
                         (1, 0, fr * (1 - fc)), (1, 1, fr * fc)):
        rr, cc = r0 + dr, c0 + dc
        ok = (rr >= 0) & (rr < rows) & (cc >= 0) & (cc < cols)
        flat += np.bincount(rr[ok] * cols + cc[ok], (weight * part)[ok], minlength=rows * cols)
    grid += flat.reshape(rows, cols).astype(grid.dtype)


def _brightness(rng, n: int, shape: float) -> np.ndarray:
    """Per-label brightness: gamma-distributed (mean 1), times a 0.65-1.35
    label-to-label spread."""
    return rng.uniform(0.65, 1.35, n) * rng.gamma(shape, 1.0 / shape, n)


def label_filaments(paths: Sequence[np.ndarray], *, shell_um: float, labels_per_um: float,
                    jitter_um: float = 0.003, brightness_shape: float = 2.0,
                    rng: np.random.Generator) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Label positions (x, y) and brightness along filament centre lines."""
    xs, ys, ws = [], [], []
    for path in paths:
        p = np.asarray(path, dtype=np.float64)[:, :2]
        seg = np.hypot(*np.diff(p, axis=0).T)
        length = float(seg.sum())
        if length <= 0:
            continue
        n = rng.poisson(labels_per_um * length)
        if n == 0:
            continue
        s = np.concatenate([[0.0], np.cumsum(seg)])
        at = rng.uniform(0.0, length, n)
        k = np.clip(np.searchsorted(s, at, side='right') - 1, 0, len(seg) - 1)
        f = (at - s[k]) / np.maximum(seg[k], 1e-12)
        point = p[k] + f[:, None] * (p[k + 1] - p[k])
        tangent = (p[k + 1] - p[k]) / np.maximum(seg[k], 1e-12)[:, None]
        normal = np.column_stack([-tangent[:, 1], tangent[:, 0]])
        lateral = shell_um * np.cos(rng.uniform(0, 2 * np.pi, n)) + rng.normal(0, jitter_um, n)
        point = point + normal * lateral[:, None]
        xs.append(point[:, 0])
        ys.append(point[:, 1])
        ws.append(_brightness(rng, n, brightness_shape))
    if not xs:
        return np.zeros(0), np.zeros(0), np.zeros(0)
    return np.concatenate(xs), np.concatenate(ys), np.concatenate(ws)


def label_tube_surfaces(paths: Sequence[np.ndarray], objects: Optional[np.ndarray], *,
                        labels_per_um2: float, jitter_um: float = 0.005,
                        brightness_shape: float = 2.0, rng: np.random.Generator):
    """Label positions (x, y, z) and brightness on the surfaces of tubes
    (x, y, z, r); arms of one object share their membrane."""
    from scipy.spatial import cKDTree

    if objects is None:
        objects = np.arange(len(paths))
    out = []
    for ident in np.unique(objects):
        arms = [np.asarray(paths[i], dtype=np.float64) for i in np.flatnonzero(objects == ident)]
        arms = [a for a in arms if a.shape[1] >= 4]
        if not arms:
            continue
        vertices = np.concatenate(arms)
        owner = np.concatenate([np.full(len(a), j) for j, a in enumerate(arms)])
        tree = cKDTree(vertices[:, :3])
        for j, arm in enumerate(arms):
            seg = np.linalg.norm(np.diff(arm[:, :3], axis=0), axis=1)
            radius = 0.5 * (arm[1:, 3] + arm[:-1, 3])
            area = 2 * np.pi * radius * seg
            # Rounded ends: a hemisphere at each.
            caps = 2 * np.pi * np.array([arm[0, 3], arm[-1, 3]]) ** 2
            n = rng.poisson(labels_per_um2 * (area.sum() + caps.sum()))
            if n == 0:
                continue
            weights = np.concatenate([area, caps]) / (area.sum() + caps.sum())
            which = rng.choice(len(weights), size=n, p=weights)
            body = which < len(seg)
            k = which[body]
            f = rng.uniform(0, 1, k.size)
            centre = arm[k, :3] + f[:, None] * (arm[k + 1, :3] - arm[k, :3])
            r = arm[k, 3] + f * (arm[k + 1, 3] - arm[k, 3])
            tangent = (arm[k + 1, :3] - arm[k, :3]) / np.maximum(seg[k], 1e-12)[:, None]
            points = [centre + r[:, None] * _around(tangent, rng.uniform(0, 2 * np.pi, k.size))]
            ends = which[~body] - len(seg)
            if ends.size:
                endPoints = np.where(ends[:, None] == 0, arm[0, :3], arm[-1, :3])
                endR = np.where(ends == 0, arm[0, 3], arm[-1, 3])
                outward = np.where(ends[:, None] == 0, arm[0, :3] - arm[1, :3],
                                   arm[-1, :3] - arm[-2, :3])
                outward /= np.maximum(np.linalg.norm(outward, axis=1), 1e-12)[:, None]
                direction = rng.normal(size=(ends.size, 3))
                direction /= np.linalg.norm(direction, axis=1)[:, None]
                flip = np.sum(direction * outward, axis=1) < 0
                direction[flip] *= -1
                points.append(endPoints + endR[:, None] * direction)
            points = np.concatenate(points)
            # Drop labels inside another arm of this object: one membrane.
            others = owner != j
            if others.any() and len(arms) > 1:
                near = tree.query_ball_point(points, r=float(vertices[others, 3].max()) + 0.05)
                keep = np.ones(len(points), dtype=bool)
                for i, hits in enumerate(near):
                    hits = [h for h in hits if owner[h] != j]
                    if hits:
                        d = np.linalg.norm(vertices[hits, :3] - points[i], axis=1)
                        if np.any(d < vertices[hits, 3] - 0.01):
                            keep[i] = False
                points = points[keep]
            points = points + rng.normal(0, jitter_um, points.shape)
            out.append(np.column_stack([points, _brightness(rng, len(points), brightness_shape)]))
    if not out:
        return np.zeros((0, 4))
    return np.concatenate(out)


def _around(tangent: np.ndarray, phi: np.ndarray) -> np.ndarray:
    """Unit vectors perpendicular to ``tangent`` at angle ``phi``."""
    helper = np.where(np.abs(tangent[:, 2:3]) < 0.9, [[0.0, 0.0, 1.0]], [[1.0, 0.0, 0.0]])
    u = np.cross(tangent, helper)
    u /= np.maximum(np.linalg.norm(u, axis=1), 1e-12)[:, None]
    v = np.cross(tangent, u)
    return np.cos(phi)[:, None] * u + np.sin(phi)[:, None] * v


def render(channel: Mapping, folder: Path, *, field_um: Tuple[float, float], texel_um: float,
           seed: int) -> List[Tuple[np.ndarray, float]]:
    """A manifest channel's ``geometry`` as density planes ``[(density, z_um)]``
    on a texel grid covering ``field_um`` (x, y)."""
    spec = channel['geometry']
    kind = str(spec.get('kind', 'filaments'))
    if kind not in GEOMETRY_KINDS:
        raise ValueError(f'geometry "kind" is one of {", ".join(GEOMETRY_KINDS)}, not {kind!r}')
    file = (folder / str(spec['file'])).resolve()
    if not file.is_file():
        raise ValueError(f'no geometry file {spec["file"]!r}')
    rng = np.random.default_rng(int(spec.get('seed', 0)) + int(seed))
    cols = int(round(field_um[0] / texel_um))
    rows = int(round(field_um[1] / texel_um))
    paths = read_paths(file)
    if kind == 'filaments':
        x, y, w = label_filaments(
            paths, shell_um=float(spec.get('shellRadiusUm', 0.0)),
            labels_per_um=float(spec.get('labelsPerUm', 200.0)),
            jitter_um=float(spec.get('jitterUm', 0.003)),
            brightness_shape=float(spec.get('brightnessShape', 2.0)), rng=rng)
        grid = np.zeros((rows, cols), dtype=np.float32)
        _splat(grid, x / texel_um - 0.5, y / texel_um - 0.5, w)
        return [(grid, 0.0)]
    labels = label_tube_surfaces(
        paths, object_ids(file), labels_per_um2=float(spec.get('labelsPerUm2', 600.0)),
        jitter_um=float(spec.get('jitterUm', 0.005)),
        brightness_shape=float(spec.get('brightnessShape', 2.0)), rng=rng)
    spacing = float(spec.get('planeSpacingUm', 0.2))
    if labels.size == 0:
        return [(np.zeros((rows, cols), dtype=np.float32), 0.0)]
    z = labels[:, 2]
    k0 = int(np.floor(z.min() / spacing))
    k1 = int(np.ceil(z.max() / spacing))
    planes = []
    for k in range(k0, k1 + 1):
        # Each label shared between its two nearest planes, linearly in z.
        share = np.clip(1.0 - np.abs(z / spacing - k), 0.0, 1.0)
        hit = share > 0
        if not hit.any():
            continue
        grid = np.zeros((rows, cols), dtype=np.float32)
        _splat(grid, labels[hit, 0] / texel_um - 0.5, labels[hit, 1] / texel_um - 0.5,
               labels[hit, 3] * share[hit])
        planes.append((grid, k * spacing))
    return planes


__all__ = ['GEOMETRY_KINDS', 'label_filaments', 'label_tube_surfaces', 'object_ids',
           'read_paths', 'render']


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
