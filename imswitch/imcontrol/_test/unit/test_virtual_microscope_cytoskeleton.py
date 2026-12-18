"""The procedural cell generator: outline, nucleus, microtubules and vimentin
(``virtual_microscope.cytoskeleton``), and the ``cells`` preset and shipped
``tubulin`` sample drawn with it."""
import numpy as np
import pytest

from imswitch.imcontrol.model.virtual_microscope import cytoskeleton as cs

FIELD = (44.4, 35.2)


@pytest.fixture(scope='module')
def cell():
    rng = np.random.default_rng(4)
    shape = cs.spread_cell(rng, FIELD)
    return shape, cs.microtubules(shape, rng)


def _points(paths):
    return np.concatenate(paths)


def test_the_cell_fits_the_field_and_holds_its_nucleus(cell):
    shape, _ = cell
    theta = np.linspace(0, 2 * np.pi, 360, endpoint=False)
    x = shape.centre[0] + shape.radius_at(theta) * np.cos(theta)
    y = shape.centre[1] + shape.radius_at(theta) * np.sin(theta)
    assert x.min() >= 1.9 and x.max() <= FIELD[0] - 1.9
    assert y.min() >= 1.9 and y.max() <= FIELD[1] - 1.9
    t = np.linspace(0, 2 * np.pi, 90)
    a, b = shape.nucleus_axes
    c, s = np.cos(shape.nucleus_angle), np.sin(shape.nucleus_angle)
    nx = shape.nucleus_centre[0] + c * a * np.cos(t) - s * b * np.sin(t)
    ny = shape.nucleus_centre[1] + s * a * np.cos(t) + c * b * np.sin(t)
    assert shape.inside_cell(nx, ny, 0.5).all()
    mask = shape.compartments(FIELD, 0.1)
    assert set(np.unique(mask)) == {0, 1, 2}


def test_microtubules_stay_in_the_cytoplasm(cell):
    shape, paths = cell
    p = _points(paths)
    assert shape.inside_cell(p[:, 0], p[:, 1]).all()
    assert (shape.nucleus_level(p[:, 0], p[:, 1]) > 0.98).all()


def test_microtubules_radiate_from_a_centrosome_to_the_edge(cell):
    """The aster: many minus ends together beside the nucleus, plus ends
    spread out to the edge -- not filaments circling the nucleus (the
    shipped sample looked like a cage; audit 2026-12-18)."""
    shape, paths = cell
    starts = np.array([p[0] for p in paths])
    ends = np.array([p[-1] for p in paths])
    # Half the minus ends within 2.5 µm of their median: the centrosome.
    hub = np.median(starts, axis=0)
    assert np.median(np.hypot(*(starts - hub).T)) < 2.5
    # Plus ends far out: many of the long ones (not the free segments)
    # within 2 µm of the edge.
    long = np.array([np.hypot(*np.diff(p, axis=0).T).sum() > 8.0 for p in paths])
    near_edge = shape.edge_distance(ends[:, 0], ends[:, 1]) < 2.0
    assert near_edge[long].mean() > 0.4          # the rest end in the cytoplasm (dynamic)
    # Radial, not circumferential: away from the nucleus and the edge, the
    # filaments run mostly along the line to the hub.
    radial = []
    for p in paths:
        mid = 0.5 * (p[1:] + p[:-1])
        d = np.diff(p, axis=0)
        r = mid - hub
        ok = (shape.edge_distance(mid[:, 0], mid[:, 1]) > 2.0) & (
            shape.nucleus_level(mid[:, 0], mid[:, 1]) > 1.4) & (np.hypot(*r.T) > 3.0)
        cos = np.abs((d * r).sum(1)) / np.maximum(np.hypot(*d.T) * np.hypot(*r.T), 1e-9)
        radial.extend(cos[ok])
    assert np.median(radial) > 0.75


def test_some_microtubules_run_along_the_edge(cell):
    shape, paths = cell
    along = 0
    for p in paths:
        mid = 0.5 * (p[1:] + p[:-1])
        d = np.diff(p, axis=0)
        near = shape.edge_distance(mid[:, 0], mid[:, 1]) < 0.8
        if near.sum() < 10:
            continue
        normal = shape.edge_normal(mid[near, 0], mid[near, 1])
        cos = np.abs((d[near] * normal).sum(1)) / np.maximum(np.hypot(*d[near].T), 1e-9)
        along += np.median(cos) < 0.4
    assert along >= 20


def test_the_same_seed_draws_the_same_cell():
    def draw():
        rng = np.random.default_rng(9)
        shape = cs.spread_cell(rng, FIELD)
        return _points(cs.microtubules(shape, rng, n_centrosomal=40, n_golgi=10, n_free=5))
    assert np.array_equal(draw(), draw())


def test_vimentin_crowds_round_the_nucleus_and_thins_towards_the_edge():
    rng = np.random.default_rng(1)
    shape = cs.spread_cell(rng, FIELD, radius_um=12.0, nucleus_shift=(0.05, 0.15))
    paths = cs.vimentin(shape, rng)
    near, rest = cs.length_density(paths, shape, FIELD)
    assert near > 1.5 * rest > 0
    p = _points(paths)
    assert shape.inside_cell(p[:, 0], p[:, 1]).all()
    assert np.percentile(shape.edge_distance(p[:, 0], p[:, 1]), 5) > 0.5


def test_the_cells_preset_has_a_cell_over_the_centre_with_its_microtubules():
    from imswitch.imcontrol.model.virtual_microscope import presets
    density, labels, names = presets.draw(0, 'cells')
    half = labels.shape[0] // 2
    centre = labels[half - 40:half + 40, half - 40:half + 40]
    assert (centre > 0).mean() > 0.9                  # a cell, not the coverslip
    assert {'cytoplasm', 'nucleus', 'membrane', 'microtubule', 'actin'} <= set(names)
    assert (labels == names.index('microtubule')).sum() > 10000


def test_the_shipped_tubulin_sample_is_the_generators():
    """tools/build_virtual_samples.py draws it with this module (seed 4): a
    radial array, its minus ends at a centrosome beside the nucleus."""
    from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
    specimen = MockSample.from_property({'axes': {'X': 1.0}, 'image': 'tubulin'}).specimen
    labels, names = specimen.labels()
    assert names[:3] == ('none', 'cytoplasm', 'nucleus')
    assert 0.25 < (labels > 0).mean() < 0.7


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
