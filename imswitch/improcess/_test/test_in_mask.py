"""The in-mask processor: points kept where a scan image shows the cell."""
import numpy as np

from imswitch.improcess.model import PointsResult
from imswitch.improcess.processors.in_mask import InMaskProcessor, cell_mask
from imswitch.improcess.processors.in_mask.processor import inside


def _cell_of_filaments(step=0.1, n=200):
    """Wavy filaments filling a disc of 6 um radius around a 2 um empty
    nucleus, plus a lone bead far out: a cell as a confocal scan shows it."""
    y, x = (np.mgrid[0:n, 0:n] - n / 2 + 0.5) * step
    r = np.hypot(x, y)
    image = np.zeros((n, n))
    for k in range(12):
        angle = k * np.pi / 12
        d = np.abs(x * np.sin(angle) - y * np.cos(angle) + 0.3 * np.sin(3 * x + k))
        image += np.exp(-0.5 * (d / 0.1) ** 2) * ((r < 6) & (r > 2))
    image += 3 * np.exp(-0.5 * ((x - 8.5) ** 2 + (y + 8.5) ** 2) / 0.1 ** 2)
    return image + 0.02 * np.random.default_rng(0).random((n, n)), x, y, r


def test_the_cell_mask_is_the_cell_with_its_nucleus_and_not_a_bead():
    image, x, y, r = _cell_of_filaments()
    mask = cell_mask(image, 0.1)
    assert mask[r < 5.5].mean() > 0.95                       # the cell, nucleus filled in
    assert mask[r > 7.5].mean() < 0.02                       # nothing far off it (it grows ~1 um)
    assert not mask[np.hypot(x - 8.5, y + 8.5) < 0.3].any()  # the bead is too small


def test_points_are_kept_on_the_mask_as_the_scan_geometry_places_it():
    mask = np.zeros((10, 20), bool)
    mask[2:5, 10:15] = True
    geometry = {'axes': [{'device': 'X', 'first_um': -1.0, 'step_um': 0.1, 'count': 20},
                         {'device': 'Y', 'first_um': 3.0, 'step_um': 0.1, 'count': 10}]}
    # X 0.0..0.4 is columns 10..14, Y 3.2..3.4 rows 2..4.
    on = inside(mask, geometry, {'X': np.array([0.2, 0.2, -0.9, 5.0]),
                                 'Y': np.array([3.3, 3.8, 3.3, 3.3])})
    assert on.tolist() == [True, False, False, False]


def test_without_a_recording_the_points_are_dropped_or_kept_as_asked():
    points = PointsResult('events', np.array([[1.0, 2.0], [3.0, 4.0]]), frame='scanner:galvo')
    processor = InMaskProcessor()
    dropped = processor.apply(points, processor.default_params())
    assert dropped.coordinates.shape == (0, 2) and dropped.frame == 'scanner:galvo'
    assert 'no point kept' in dropped.metadata['in_mask']
    kept = processor.apply(points, {**processor.default_params(), 'missing': 'keep'})
    assert kept.coordinates.shape == (2, 2)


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
