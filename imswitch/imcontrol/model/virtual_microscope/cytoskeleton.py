"""Procedural cells for the virtual microscope: outline, nucleus and cytoskeleton.

A spread interphase cell drawn the way its parts are built rather than traced:

* the **outline** is a smooth, irregular closed curve (a few low Fourier modes
  of a circle, plus lamellar lobes), and the **nucleus** an ellipse displaced
  from the cell's centre;
* **microtubules** grow from a centrosome beside the nucleus (and a few from
  the Golgi around it), as semi-flexible polymers -- a persistence length of
  tens of micrometres, so nearly straight over a cell -- that bend around the
  nucleus, and at the cell edge either stop or turn and run along it, as
  microtubules in spread cells do. Lengths are drawn so most reach the
  periphery, which gives the radial aster, dense at the centrosome, thinning
  outwards, with edge-parallel runs at the rim;
* **vimentin** grows as wavy, softer filaments (persistence length a few
  micrometres) that start around the nucleus and wrap it, many staying in
  the perinuclear cage, some reaching out, with short squiggles in the
  lamella.

Everything is in micrometres from the field's upper-left corner (x right, y
down), as the shipped samples' centre lines are. Plain numpy; the paths go to
:func:`geometry.label_filaments` like any other sample's.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np


@dataclass(frozen=True)
class CellShape:
    """The outline (polar, about ``centre``) and the nucleus (an ellipse)."""

    centre: Tuple[float, float]
    #: Radius of the outline at ``angles`` (radians, evenly spaced over 2 pi).
    radii: np.ndarray
    nucleus_centre: Tuple[float, float]
    nucleus_axes: Tuple[float, float]       # semi-axes, µm
    nucleus_angle: float                    # radians

    def radius_at(self, theta) -> np.ndarray:
        """The outline's radius in direction ``theta`` (periodic, linear)."""
        n = self.radii.size
        t = (np.asarray(theta, dtype=float) % (2 * math.pi)) / (2 * math.pi) * n
        i0 = np.floor(t).astype(int) % n
        f = t - np.floor(t)
        return self.radii[i0] * (1 - f) + self.radii[(i0 + 1) % n] * f

    def inside_cell(self, x, y, margin=0.0) -> np.ndarray:
        dx, dy = np.asarray(x) - self.centre[0], np.asarray(y) - self.centre[1]
        return np.hypot(dx, dy) < self.radius_at(np.arctan2(dy, dx)) - margin

    def edge_distance(self, x, y) -> np.ndarray:
        """Radial distance to the outline (positive inside)."""
        dx, dy = np.asarray(x) - self.centre[0], np.asarray(y) - self.centre[1]
        return self.radius_at(np.arctan2(dy, dx)) - np.hypot(dx, dy)

    def _nucleus_frame(self, x, y):
        c, s = math.cos(self.nucleus_angle), math.sin(self.nucleus_angle)
        dx, dy = np.asarray(x) - self.nucleus_centre[0], np.asarray(y) - self.nucleus_centre[1]
        return (c * dx + s * dy) / self.nucleus_axes[0], (-s * dx + c * dy) / self.nucleus_axes[1]

    def nucleus_level(self, x, y) -> np.ndarray:
        """The ellipse's level, 1 on its edge, below 1 inside."""
        u, v = self._nucleus_frame(x, y)
        return np.hypot(u, v)

    def nucleus_normal(self, x, y) -> np.ndarray:
        """Outward unit normal of the nucleus's level set at the points (N x 2)."""
        u, v = self._nucleus_frame(x, y)
        a, b = self.nucleus_axes
        gu, gv = u / a, v / b                                 # gradient in the frame
        c, s = math.cos(self.nucleus_angle), math.sin(self.nucleus_angle)
        gx, gy = c * gu - s * gv, s * gu + c * gv
        norm = np.maximum(np.hypot(gx, gy), 1e-12)
        return np.stack([gx / norm, gy / norm], axis=-1)

    def edge_normal(self, x, y) -> np.ndarray:
        """Outward unit normal of the outline near the points (N x 2)."""
        h = 0.05
        g = np.stack([
            (self.edge_distance(np.asarray(x) - h, y) - self.edge_distance(np.asarray(x) + h, y)),
            (self.edge_distance(x, np.asarray(y) - h) - self.edge_distance(x, np.asarray(y) + h)),
        ], axis=-1)
        return g / np.maximum(np.linalg.norm(g, axis=-1, keepdims=True), 1e-12)

    def random_points(self, rng, count, *, edge_um=0.0, nucleus_level=1.0) -> np.ndarray:
        """``count`` points uniformly in the cytoplasm, at least ``edge_um`` from
        the outline and outside the nucleus's ``nucleus_level`` ellipse."""
        reach = float(self.radii.max())
        out = np.zeros((0, 2))
        while len(out) < count:
            p = np.asarray(self.centre) + rng.uniform(-reach, reach, (4 * count + 8, 2))
            ok = (self.inside_cell(p[:, 0], p[:, 1], edge_um)
                  & (self.nucleus_level(p[:, 0], p[:, 1]) > nucleus_level))
            out = np.concatenate([out, p[ok]])
        return out[:count]

    def compartments(self, field_um, pixel_um) -> np.ndarray:
        """0 outside, 1 cytoplasm, 2 nucleus, on a pixel grid of ``field_um``."""
        cols = int(round(field_um[0] / pixel_um))
        rows = int(round(field_um[1] / pixel_um))
        x = (np.arange(cols) + 0.5) * pixel_um
        y = (np.arange(rows) + 0.5) * pixel_um
        xx, yy = np.meshgrid(x, y)
        out = np.zeros((rows, cols), dtype=np.uint8)
        out[self.inside_cell(xx, yy)] = 1
        out[self.nucleus_level(xx, yy) < 1.0] = 2
        return out


def spread_cell(rng: np.random.Generator, field_um, *, radius_um: float = 14.0,
                nucleus_um: Tuple[float, float] = (6.0, 4.4),
                centre: Optional[Tuple[float, float]] = None,
                nucleus_shift: Tuple[float, float] = (0.2, 0.35)) -> CellShape:
    """A spread interphase cell centred in ``field_um`` (or at ``centre``,
    then not fitted to the field): an irregular outline with one to three
    lamellar lobes, and a nucleus displaced away from the widest lobe."""
    width, height = field_um
    n = 720
    theta = np.linspace(0.0, 2 * math.pi, n, endpoint=False)
    r = np.ones(n)
    for k, amplitude in ((2, 0.16), (3, 0.08), (4, 0.05), (5, 0.03), (7, 0.015)):
        r += rng.normal(0.0, amplitude) * np.cos(k * theta + rng.uniform(0, 2 * math.pi))
    for _ in range(int(rng.integers(1, 4))):                 # lamellar lobes
        at, width_rad = rng.uniform(0, 2 * math.pi), rng.uniform(0.25, 0.6)
        d = np.angle(np.exp(1j * (theta - at)))
        r += rng.uniform(0.12, 0.3) * np.exp(-0.5 * (d / width_rad) ** 2)
    r = radius_um * r / r.mean()
    # Fit the field, at least 2 µm from its edges: scaled down as a whole
    # (clipping would give the cell straight sides).
    if centre is None:
        centre = (width / 2.0, height / 2.0)
        x, y = r * np.cos(theta), r * np.sin(theta)
        fit = min(1.0, (width / 2.0 - 2.0) / np.abs(x).max(),
                  (height / 2.0 - 2.0) / np.abs(y).max())
        r = r * fit
        nucleus_um = (nucleus_um[0] * fit, nucleus_um[1] * fit)
        radius_um *= fit
    centre = (float(centre[0]), float(centre[1]))
    # The nucleus away from the widest lobe, as in a polarised cell.
    lead = theta[int(np.argmax(r))]
    shift = rng.uniform(*nucleus_shift) * radius_um
    nc = (centre[0] - shift * math.cos(lead), centre[1] - shift * math.sin(lead))
    a, b = nucleus_um[0] * rng.uniform(0.9, 1.1), nucleus_um[1] * rng.uniform(0.9, 1.1)
    return CellShape(centre=centre, radii=r, nucleus_centre=nc, nucleus_axes=(a, b),
                     nucleus_angle=float(lead + rng.normal(0.0, 0.3)))


def _grow(shape: CellShape, rng, starts, angles, lengths, *, step_um, persistence_um,
          wiggle_um=0.0, edge_stop=0.3, edge_follow=True, nucleus_margin_um=0.25,
          edge_margin_um=0.35, turn_rate=0.35) -> List[np.ndarray]:
    """Grow polymers from ``starts`` at ``angles`` to ``lengths``, all at once.

    Each step bends the direction by a random angle of variance step /
    persistence (a worm-like chain), plus a slowly varying ``wiggle`` of the
    same kind with a shorter memory. A tip reaching the nucleus turns along
    it; one reaching the cell edge stops with probability ``edge_stop``, else
    (``edge_follow``) turns to run along the edge until its length is used.
    """
    pos = np.asarray(starts, dtype=float).copy()
    theta = np.asarray(angles, dtype=float).copy()
    remaining = np.asarray(lengths, dtype=float).copy()
    n = pos.shape[0]
    alive = remaining > 0
    curl = np.zeros(n)
    paths = [[p.copy()] for p in pos]
    sigma = math.sqrt(step_um / persistence_um)
    wiggle = math.sqrt(step_um / wiggle_um) if wiggle_um else 0.0
    following = np.zeros(n, dtype=bool)
    for _ in range(int(np.ceil(remaining.max() / step_um)) + 1):
        if not alive.any():
            break
        idx = np.nonzero(alive)[0]
        theta[idx] += rng.normal(0.0, sigma, idx.size)
        if wiggle:
            curl[idx] = 0.9 * curl[idx] + rng.normal(0.0, wiggle, idx.size)
            theta[idx] += 0.3 * curl[idx]
        d = np.stack([np.cos(theta[idx]), np.sin(theta[idx])], axis=1)
        cand = pos[idx] + step_um * d
        # The nucleus: turn along it (away from its centre's side).
        level = shape.nucleus_level(cand[:, 0], cand[:, 1])
        near = level < 1.0 + nucleus_margin_um / min(shape.nucleus_axes)
        if near.any():
            normal = shape.nucleus_normal(cand[near, 0], cand[near, 1])
            dn = d[near]
            tangent = dn - (dn * normal).sum(axis=1, keepdims=True) * normal
            tangent += 0.6 * normal                        # and lean away from it
            tangent /= np.maximum(np.linalg.norm(tangent, axis=1, keepdims=True), 1e-12)
            new = (1 - turn_rate) * dn + turn_rate * tangent * 4
            theta[idx[near]] = np.arctan2(new[:, 1], new[:, 0])
            d[near] = np.stack([np.cos(theta[idx[near]]), np.sin(theta[idx[near]])], axis=1)
            cand[near] = pos[idx[near]] + step_um * d[near]
        # The cell edge: stop, or run along it.
        edge = shape.edge_distance(cand[:, 0], cand[:, 1]) < edge_margin_um
        if edge.any():
            hit = idx[edge]
            newly = ~following[hit]
            stop = newly & (rng.random(hit.size) < edge_stop)
            if not edge_follow:
                stop[:] = True
            alive[hit[stop]] = False
            keep = ~stop
            if keep.any():
                k = hit[keep]
                following[k] = True
                normal = shape.edge_normal(cand[edge][keep, 0], cand[edge][keep, 1])
                dk = d[edge][keep]
                tangent = dk - (dk * normal).sum(axis=1, keepdims=True) * normal
                tangent -= 0.35 * normal                   # back inside
                tangent /= np.maximum(np.linalg.norm(tangent, axis=1, keepdims=True), 1e-12)
                theta[k] = np.arctan2(tangent[:, 1], tangent[:, 0])
                where = np.nonzero(edge)[0][keep]
                d[where] = tangent
                cand[where] = pos[k] + step_um * tangent
        moving = alive[idx]
        idx, cand = idx[moving], cand[moving]
        # Never outside the cell nor in the nucleus, whatever the turn.
        ok = shape.inside_cell(cand[:, 0], cand[:, 1], margin=0.05) & (
            shape.nucleus_level(cand[:, 0], cand[:, 1]) >= 0.99)
        alive[idx[~ok]] = False
        idx, cand = idx[ok], cand[ok]
        pos[idx] = cand
        remaining[idx] -= step_um
        alive[idx[remaining[idx] <= 0]] = False
        for i, p in zip(idx, cand):
            paths[i].append(p)
    return [np.asarray(p) for p in paths if len(p) >= 3]


def _smooth(path: np.ndarray, sigma_points: float = 2.0) -> np.ndarray:
    if len(path) < 7:
        return path
    from scipy.ndimage import gaussian_filter1d
    out = gaussian_filter1d(path, sigma_points, axis=0, mode='nearest')
    out[0], out[-1] = path[0], path[-1]
    return out


def _ray_to_edge(shape: CellShape, start, angle) -> np.ndarray:
    """Distance from ``start`` to the outline along ``angle`` (µm, coarse)."""
    s = np.linspace(0.0, 80.0, 801)
    x = start[0] + np.cos(angle)[:, None] * s[None, :]
    y = start[1] + np.sin(angle)[:, None] * s[None, :]
    inside = shape.inside_cell(x, y)
    first_out = np.argmax(~inside, axis=1)
    return s[np.where(first_out > 0, first_out, len(s) - 1)]


def microtubules(shape: CellShape, rng: np.random.Generator, *, n_centrosomal: int = 260,
                 n_golgi: int = 110, n_free: int = 70, persistence_um: float = 22.0,
                 step_um: float = 0.1) -> List[np.ndarray]:
    """Microtubule centre lines of ``shape``: a radial array from a centrosome
    beside the nucleus, some Golgi-derived ones around it, and short free
    segments in the cytoplasm."""
    nc = np.asarray(shape.nucleus_centre)
    towards = np.asarray(shape.centre) - nc
    towards = towards / max(np.linalg.norm(towards), 1e-9)
    # The centrosome just off the nucleus, on the side facing the cell centre.
    a, b = shape.nucleus_axes
    for t in np.linspace(0.0, 30.0, 601):
        point = nc + towards * t
        if shape.nucleus_level(*point) >= 1.0 + 0.9 / min(a, b):
            centrosome = point
            break
    else:
        centrosome = nc + towards * (max(a, b) + 1.0)
    paths: List[np.ndarray] = []

    def grow(starts, angles, scale, **kw):
        reach = _ray_to_edge(shape, starts.T if starts.ndim == 1 else starts.mean(0), angles)
        lengths = reach * rng.uniform(0.75, 1.0, angles.size) + rng.exponential(scale, angles.size)
        return _grow(shape, rng, starts, angles, lengths, step_um=step_um,
                     persistence_um=persistence_um, **kw)

    # Minus ends anchored over the pericentriolar material and the
    # appendages, 0.3-1.2 µm out, heading away: twenty of them at one point
    # would make the centrosome the sample's brightest spot by far.
    angles = rng.uniform(0.0, 2 * math.pi, n_centrosomal)
    out = rng.uniform(0.3, 1.2, n_centrosomal)
    starts = centrosome + out[:, None] * np.stack([np.cos(angles), np.sin(angles)], axis=1)
    keep = (shape.nucleus_level(starts[:, 0], starts[:, 1]) > 1.02) & shape.inside_cell(
        starts[:, 0], starts[:, 1], 0.5)
    starts, angles = starts[keep], angles[keep]
    paths += grow(starts, angles, 6.0, edge_stop=0.35, wiggle_um=60.0, turn_rate=0.3)
    golgi = centrosome + rng.normal(0.0, 2.2, (n_golgi, 2))
    golgi = golgi[shape.inside_cell(golgi[:, 0], golgi[:, 1], 1.0)
                  & (shape.nucleus_level(golgi[:, 0], golgi[:, 1]) > 1.1)]
    angles = rng.uniform(0.0, 2 * math.pi, len(golgi))
    paths += grow(golgi, angles, 5.0, edge_stop=0.4, wiggle_um=60.0, turn_rate=0.3)
    # Free segments (released or severed), anywhere in the cytoplasm.
    free = shape.random_points(rng, n_free, edge_um=1.5, nucleus_level=1.15)
    paths += _grow(shape, rng, free, rng.uniform(0, 2 * math.pi, len(free)),
                   rng.gamma(2.0, 2.0, len(free)), step_um=step_um,
                   persistence_um=persistence_um, edge_stop=0.8)
    return [_smooth(p) for p in paths]


def vimentin(shape: CellShape, rng: np.random.Generator, *, n_cage: int = 200,
             n_extended: int = 150, n_squiggles: int = 90,
             step_um: float = 0.1) -> List[np.ndarray]:
    """Vimentin centre lines: a perinuclear cage of wavy filaments wrapping
    the nucleus, others reaching out into the cytoplasm, short squiggles
    further out. Vimentin thins out towards the edge: the lamella has little
    of it, so no filament runs along the edge."""
    a, b = shape.nucleus_axes
    nc = np.asarray(shape.nucleus_centre)
    phi = shape.nucleus_angle
    paths: List[np.ndarray] = []

    def ring_points(count, lo, hi):
        t = rng.uniform(0, 2 * math.pi, count)
        s = rng.uniform(lo, hi, count)
        u, v = a * s * np.cos(t), b * s * np.sin(t)
        x = nc[0] + u * math.cos(phi) - v * math.sin(phi)
        y = nc[1] + u * math.sin(phi) + v * math.cos(phi)
        return np.stack([x, y], axis=1), t

    # The cage: start near the nucleus, head along it (tangentially).
    starts, t = ring_points(n_cage, 1.08, 1.6)
    tangent = np.arctan2(b * np.cos(t), -a * np.sin(t)) + phi
    tangent += np.where(rng.random(n_cage) < 0.5, 0.0, math.pi) + rng.normal(0, 0.35, n_cage)
    paths += _grow(shape, rng, starts, tangent, rng.gamma(3.0, 5.0, n_cage), step_um=step_um,
                   persistence_um=10.0, wiggle_um=25.0, edge_follow=False,
                   edge_margin_um=0.8, nucleus_margin_um=0.3, turn_rate=0.35)
    # Out into the cytoplasm, wavy.
    starts, t = ring_points(n_extended, 1.1, 1.9)
    outward = np.arctan2(starts[:, 1] - nc[1], starts[:, 0] - nc[0]) + rng.normal(0, 0.6, n_extended)
    paths += _grow(shape, rng, starts, outward, rng.gamma(2.5, 6.0, n_extended), step_um=step_um,
                   persistence_um=8.0, wiggle_um=20.0, edge_follow=False, edge_margin_um=1.2)
    # Squiggles: short, curly, nearer the edge.
    pts = shape.random_points(rng, n_squiggles, edge_um=2.0, nucleus_level=1.6)
    paths += _grow(shape, rng, pts, rng.uniform(0, 2 * math.pi, len(pts)),
                   rng.gamma(2.0, 0.5, len(pts)), step_um=0.05, persistence_um=2.0,
                   wiggle_um=4.0, edge_follow=False, edge_margin_um=1.5)
    return [_smooth(p, 1.5) for p in paths]


def length_density(paths, shape: CellShape, field_um, pixel_um: float = 0.02):
    """Centre-line length per area (µm / µm²), within 2 µm of the nucleus and
    in the rest of the cytoplasm, as the shipped samples' references say."""
    mask = shape.compartments(field_um, pixel_um)
    from scipy.ndimage import distance_transform_edt
    near = (distance_transform_edt(mask != 2) * pixel_um <= 2.0) & (mask == 1)
    rest = (mask == 1) & ~near
    lengths = {'near': 0.0, 'rest': 0.0}
    for p in paths:
        mid = 0.5 * (p[1:] + p[:-1])
        seg = np.linalg.norm(np.diff(p, axis=0), axis=1)
        c = np.clip((mid[:, 0] / pixel_um).astype(int), 0, mask.shape[1] - 1)
        r = np.clip((mid[:, 1] / pixel_um).astype(int), 0, mask.shape[0] - 1)
        lengths['near'] += float(seg[near[r, c]].sum())
        lengths['rest'] += float(seg[rest[r, c]].sum())
    area = pixel_um ** 2
    return (lengths['near'] / max(near.sum() * area, 1e-9),
            lengths['rest'] / max(rest.sum() * area, 1e-9))


__all__ = ['CellShape', 'length_density', 'microtubules', 'spread_cell', 'vimentin']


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
