"""Viewer points <-> scanner positions for a live point-scan layer (plan §5.5).

Every rotation and flip of the detector's display transform; a check against
napari's own Image layer transform, so the pixel-centre convention is the
viewer's and not an assumption; rectangles to per-device extents and back.
"""
import itertools

import numpy as np
import pytest

from imswitch.imcontrol.controller.display_transform import (
    DisplayTransform,
    apply_display_transform,
    raw_to_display_point,
)
from imswitch.imcontrol.controller.scan_region_mapping import (
    centred_extents,
    extents_to_rectangle,
    rectangle_to_extents,
    registration_affine,
    scan_placement,
    scanner_to_world,
    world_to_scanner,
    covering_pixels,
    displayed_devices,
    zoomed_step_um,
)
from imswitch.imcontrol.model.scan_frame import (
    AxisGeometry,
    DisplayedScanGeometry,
    FrameGeometry,
)

X = AxisGeometry('GalvoX', 0.5, 20, -4.75)
Y = AxisGeometry('GalvoY', 0.25, 8, 1.0)
GEOMETRY = FrameGeometry(axes=(X, Y))
RAW_SHAPE = (8, 20)

TRANSFORMS = [
    DisplayTransform(rotation=r, flip_x=fx, flip_y=fy)
    for r, fx, fy in itertools.product((0, 90, 180, 270), (False, True), (False, True))
]


def _label(t):
    return f'rot{t.rotation}-fx{int(t.flip_x)}-fy{int(t.flip_y)}'


def _shown(transform):
    return DisplayedScanGeometry(GEOMETRY, transform, RAW_SHAPE)


def _displayScale(transform):
    scale = [Y.step_um, X.step_um]
    _, displayed = apply_display_transform(np.zeros(RAW_SHAPE), scale, transform)
    return displayed


@pytest.mark.parametrize('transform', TRANSFORMS, ids=_label)
def test_every_pixel_centre_maps_to_its_scanner_position(transform):
    shown = _shown(transform)
    rowScale, columnScale = _displayScale(transform)
    for rawRow, rawColumn in np.ndindex(*RAW_SHAPE):
        displayRow, displayColumn = raw_to_display_point(rawRow, rawColumn, RAW_SHAPE, transform)
        world = (displayRow * rowScale, displayColumn * columnScale)
        positions = world_to_scanner(world, shown)
        assert positions['GalvoX'] == pytest.approx(X.position_um(rawColumn))
        assert positions['GalvoY'] == pytest.approx(Y.position_um(rawRow))


@pytest.mark.parametrize('transform', TRANSFORMS, ids=_label)
def test_the_world_convention_is_napaaris(transform):
    """The world coordinate of a displayed pixel is napari's, not ours."""
    napari = pytest.importorskip('napari')
    raw = np.arange(np.prod(RAW_SHAPE)).reshape(RAW_SHAPE)
    displayed, scale = apply_display_transform(raw, [Y.step_um, X.step_um], transform)
    layer = napari.layers.Image(displayed, scale=scale)
    shown = _shown(transform)
    for index in [(0, 0), (displayed.shape[0] - 1, displayed.shape[1] - 1), (2, 3)]:
        world = layer.data_to_world(index)
        rawRow, rawColumn = np.argwhere(raw == displayed[index])[0]
        positions = world_to_scanner(world, shown)
        assert positions['GalvoX'] == pytest.approx(X.position_um(rawColumn))
        assert positions['GalvoY'] == pytest.approx(Y.position_um(rawRow))


@pytest.mark.parametrize('transform', TRANSFORMS, ids=_label)
def test_scanner_positions_round_trip(transform):
    shown = _shown(transform)
    rng = np.random.default_rng(1)
    for x, y in zip(rng.uniform(-5, 5, 20), rng.uniform(0.9, 2.9, 20)):
        back = world_to_scanner(scanner_to_world({'GalvoX': x, 'GalvoY': y}, shown), shown)
        assert back['GalvoX'] == pytest.approx(x)
        assert back['GalvoY'] == pytest.approx(y)


@pytest.mark.parametrize('transform', TRANSFORMS, ids=_label)
def test_a_rectangle_over_pixels_spans_their_edges(transform):
    """Drawn over pixels 2..5 (columns) and 1..3 (rows), the region spans the
    pixels' outer edges, whatever the display rotation or flip."""
    shown = _shown(transform)
    extents = {
        'GalvoX': (X.position_um(2 - 0.5), X.position_um(5 + 0.5)),
        'GalvoY': (Y.position_um(1 - 0.5), Y.position_um(3 + 0.5)),
    }
    corners = extents_to_rectangle(extents, shown)
    back = rectangle_to_extents(corners, shown)
    for device in extents:
        assert back[device] == pytest.approx(extents[device])


def test_a_single_axis_frame_maps_its_one_axis():
    line = FrameGeometry(axes=(X,))
    shown = DisplayedScanGeometry(line, DisplayTransform(), (1, 20))
    assert world_to_scanner((0.0, 3 * X.step_um), shown) == {'GalvoX': X.position_um(3)}
    corners = extents_to_rectangle({'GalvoX': (-1.0, 2.0)}, shown)
    assert rectangle_to_extents(corners, shown)['GalvoX'] == pytest.approx((-1.0, 2.0))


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


def test_centred_extents_move_named_devices_and_keep_sizes():
    moved = centred_extents({'X': (0.0, 10.0), 'Y': (-1.0, 1.0), 'Z': (5.0, 5.0)},
                            {'X': 20.0, 'Y': 0.5})
    assert moved == {'X': (15.0, 25.0), 'Y': (-0.5, 1.5), 'Z': (5.0, 5.0)}


def test_zoomed_step_is_the_longest_side_over_the_pixel_count_on_the_nm_grid():
    assert zoomed_step_um([8.0, 4.0], 100) == pytest.approx(0.08)
    assert zoomed_step_um([4.0], 137) == pytest.approx(0.029)       # 29.197 nm, snapped
    assert zoomed_step_um([0.0004], 1000) == pytest.approx(0.001)   # never below 1 nm


def test_zoomed_step_is_never_finer_than_the_finest_useful_pixel_rounded_up_to_the_grid():
    assert zoomed_step_um([4.0], 137, finest_um=0.0375) == pytest.approx(0.038)   # up, not down to 0.037
    assert zoomed_step_um([4.0], 137, finest_um=0.02) == pytest.approx(0.029)     # not limited
    assert zoomed_step_um([4.0], 137, finest_um=0.038) == pytest.approx(0.038)    # on the grid already


def test_covering_pixels_never_leave_a_side_of_the_rectangle_uncovered():
    assert covering_pixels(0.685, 0.005) == 137
    assert covering_pixels(0.73, 0.005) == 146
    assert covering_pixels(6.81, 0.073) == 94 and 93 * 0.073 < 6.81      # rounding gave 93
    assert covering_pixels(0.0001, 0.005) == 1


# -- registering one scan's image into another's world (the frozen overview) ----------

def _grid(first_x, first_y, step_x, step_y, nx, ny, transform=DisplayTransform(), run=None):
    axes = (AxisGeometry('GalvoX', step_x, nx, first_x), AxisGeometry('GalvoY', step_y, ny, first_y))
    return DisplayedScanGeometry(FrameGeometry(axes=axes, run=run), transform, (ny, nx))


def _apply(matrix, row, col):
    out = matrix @ np.array([row, col, 1.0])
    return out[:2]


def test_the_same_grid_registers_as_the_pixel_size_in_world_units():
    shown = _grid(-4.75, -2.0, 0.5, 0.25, 20, 8)
    matrix = registration_affine(shown, shown)
    # data pixels to world micrometres: the layer's own scale, no offset
    assert matrix == pytest.approx(np.diag([0.25, 0.5, 1.0]))


def test_an_offset_grid_is_shifted_by_the_difference_of_the_first_pixels():
    overview = _grid(-9.75, -5.0, 0.5, 0.5, 20, 20)       # first pixel at -9.75 / -5.0
    current = _grid(-2.75, 1.0, 0.5, 0.5, 20, 20)         # starts 7 um right, 6 um lower
    matrix = registration_affine(overview, current)
    assert matrix[:2, 2] == pytest.approx([-5.0 - 1.0, -9.75 + 2.75])     # (row, col) of pixel 0
    assert matrix[:2, :2] == pytest.approx(np.diag([0.5, 0.5]))


def test_a_different_pixel_size_scales_by_the_overview_step_not_the_current_one():
    overview = _grid(-10.0, -10.0, 1.0, 1.0, 20, 20)
    current = _grid(-1.0, -1.0, 0.1, 0.1, 20, 20)
    matrix = registration_affine(overview, current)
    # one overview pixel is 1 um in the current layer's world, whatever its steps
    assert matrix[:2, :2] == pytest.approx(np.diag([1.0, 1.0]))
    # overview pixel (10, 10) is at scanner (0, 0): current world (1, 1)
    assert _apply(matrix, 10.0, 10.0) == pytest.approx([1.0, 1.0])


def test_a_flipped_current_display_mirrors_the_overview_into_it():
    overview = _grid(-4.5, -4.5, 1.0, 1.0, 10, 10)
    current = _grid(-4.5, -4.5, 1.0, 1.0, 10, 10, DisplayTransform(flip_x=True))
    matrix = registration_affine(overview, current)
    # the overview's left column (x = -4.5) is the current's right column: world col 9
    assert _apply(matrix, 0.0, 0.0) == pytest.approx([0.0, 9.0])
    assert _apply(matrix, 0.0, 9.0) == pytest.approx([0.0, 0.0])
    assert matrix[1, 1] == pytest.approx(-1.0)


@pytest.mark.parametrize('sourceTransform', TRANSFORMS, ids=_label)
@pytest.mark.parametrize('targetTransform', TRANSFORMS[::5], ids=_label)
def test_every_overview_pixel_lands_over_the_scanner_position_it_was_scanned_at(
        sourceTransform, targetTransform):
    """The defining property, for rotated and flipped displays of either
    scan and unequal pixel sizes: the world point the matrix gives is, in the
    current layer, over the same scanner positions."""
    source = _grid(-6.0, 3.0, 0.5, 0.75, 12, 7, sourceTransform)
    target = _grid(-2.0, 1.0, 0.125, 0.2, 40, 30, targetTransform)
    matrix = registration_affine(source, target)
    rowScale = 0.75 if sourceTransform.rotation in (0, 180) else 0.5
    colScale = 0.5 if sourceTransform.rotation in (0, 180) else 0.75
    height, width = (7, 12) if sourceTransform.rotation in (0, 180) else (12, 7)
    for row, col in ((0, 0), (height - 1, 0), (0, width - 1), (3.5, 2.25)):
        expected = world_to_scanner((row * rowScale, col * colScale), source)
        assert world_to_scanner(_apply(matrix, row, col), target) == pytest.approx(expected)


def test_scans_over_other_axes_cannot_be_registered():
    overview = _grid(-4.5, -4.5, 1.0, 1.0, 10, 10)
    other = DisplayedScanGeometry(
        FrameGeometry(axes=(AxisGeometry('GalvoX', 1.0, 10, 0.0), AxisGeometry('PiezoZ', 1.0, 10, 0.0))),
        DisplayTransform(), (10, 10))
    assert registration_affine(overview, other) is None
    line = DisplayedScanGeometry(
        FrameGeometry(axes=(AxisGeometry('GalvoX', 1.0, 10, 0.0),)), DisplayTransform(), (1, 10))
    assert registration_affine(line, overview) is None


def _xyz(first_x, first_y, step, nx, ny, nz, order=('GalvoX', 'GalvoY', 'PiezoZ')):
    steps = {'GalvoX': (step, nx, first_x), 'GalvoY': (step, ny, first_y), 'PiezoZ': (0.2, nz, 0.0)}
    axes = tuple(AxisGeometry(d, *steps[d]) for d in order)
    return DisplayedScanGeometry(FrameGeometry(axes=axes), DisplayTransform(), (nz, ny, nx))


def test_an_xyz_acquisition_registers_over_its_displayed_xy_plane():
    overview = _grid(-9.75, -5.0, 0.5, 0.5, 20, 20)
    stack = _xyz(-2.75, 1.0, 0.1, 40, 40, 12)
    matrix = registration_affine(overview, stack)
    assert matrix is not None
    assert displayed_devices(stack) == ('GalvoX', 'GalvoY')
    # same as against the XY plane alone: the stack axis does not enter
    plane = _grid(-2.75, 1.0, 0.1, 0.1, 40, 40)
    assert matrix == pytest.approx(registration_affine(overview, plane))
    for row, col in ((0, 0), (5, 7), (19, 19)):
        scanned = world_to_scanner((row * 0.5, col * 0.5), overview)
        assert world_to_scanner(_apply(matrix, row, col), stack) == pytest.approx(scanned)


def test_a_stack_whose_displayed_plane_is_not_the_overviews_is_still_refused():
    overview = _grid(-4.5, -4.5, 1.0, 1.0, 10, 10)
    assert registration_affine(overview, _xyz(0, 0, 1.0, 10, 10, 5, order=('GalvoX', 'PiezoZ', 'GalvoY'))) is None


def test_placement_ignores_the_run_and_iteration():
    first = _grid(0.0, 0.0, 1.0, 1.0, 5, 5, run=1)
    again = _grid(0.0, 0.0, 1.0, 1.0, 5, 5, run=2)
    assert first != again and scan_placement(first) == scan_placement(again)
    assert scan_placement(first) != scan_placement(_grid(1.0, 0.0, 1.0, 1.0, 5, 5))
    assert scan_placement(None) is None
