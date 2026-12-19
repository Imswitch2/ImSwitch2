"""Scan regions, the Qt-free part: an overview's mask, carried by the pipeline's calibration object into scanner
micrometres, planned as one regions path on the expert mock setup's real limits and range."""
import json

import numpy as np
import pytest

from imswitch.imcommon.model.smartpipeline import ScaleFlip
from imswitch.imcontrol.model import SetupInfo
from imswitch.imcontrol.model.scan_program.regions import region_scan_program
from imswitch.imcontrol.model.smartpipeline.regions_input import (
    ScanRegionsError, grid_affine, mask_of, plan_from_overview, scanner_limits, scanner_mask,
)

SETUP_FILE = 'imswitch/_data/user_defaults/imcontrol_setups/mock/point_scanning/expert_mock_scan_setup.json'
with open(SETUP_FILE) as _file:
    SETUP_DICT = json.load(_file)
SETUP = SetupInfo.from_json(json.dumps(SETUP_DICT), infer_missing=True)
CAMERA, GALVO = 'detector:Camera', 'scanner:galvo'
#: 64 x 64 camera pixels of 0.5 µm about the centre pixel (32, 32): rows/columns -16 ... 15.5 µm.
CALIBRATION = ScaleFlip('cam_to_scan', CAMERA, GALVO, pixel_size=(0.5, 0.5), origin=(32.0, 32.0))
DWELL = 1e-5


def _overview():
    mask = np.zeros((64, 64), np.uint16)
    mask[0:6, 0:8] = 1          # the overview's top-left corner (row 0, column 0)
    mask[40:50, 50:60] = 2
    return mask


def _plan(**changes):
    kwargs = dict(devices=('Y', 'X'), setup_info=SETUP, dwell_s=DWELL, margin_px=0)
    kwargs.update(changes)
    return plan_from_overview(_overview(), CALIBRATION, **kwargs)


def test_the_mask_is_mapped_by_the_calibration_and_the_program_has_the_right_field():
    plan, record = _plan()
    assert plan.field_shape == (64, 64) and plan.pixel_um == pytest.approx(0.5)
    # pixel (0, 0) of the scan grid is the overview's (0, 0) pixel: (0 - 32) * 0.5 = -16 um on both axes
    assert plan.field_first_um == pytest.approx((-16.0, -16.0))
    assert record['mapping']['transform'] == 'cam_to_scan'
    assert record['mapping']['matrix_um_per_px'] == [[0.5, 0.0], [0.0, 0.5]]
    assert record['mapping']['offset_um'] == pytest.approx([-16.0, -16.0])
    assert record['summary']['regions'] == 2 and record['summary']['pixels_scanned'] == 6 * 8 + 10 * 10
    program = region_scan_program(plan, x_device='X', y_device='Y', approach_s=5e-3)
    assert program.trajectory.pattern == 'regions' and program.trajectory.devices == ('X', 'Y')


def test_a_region_at_the_overviews_corner_lands_at_the_scanners_corner():
    plan, _ = _plan()
    seg = plan.as_params()['segments']
    lines = [(p0, p1) for k, p0, p1 in zip(seg['kind'], seg['p0'], seg['p1']) if k == 0]
    xs = [p[0] for line in lines for p in line]
    ys = [p[1] for line in lines for p in line]
    # the 8 x 6 px region at the corner spans x -16 ... -12 and y -16 ... -13 (pixel centres, half a pixel outward)
    corner = [(x, y) for x, y in zip(xs, ys) if x < -10 and y < -10]
    assert corner and min(x for x, _ in corner) == pytest.approx(-16.25, abs=0.3)
    assert min(ys) == pytest.approx(-16.25, abs=0.3) and max(ys) < 10
    # the second region (rows 40-49, columns 50-59) is at +4 ... +9 in y and +9 ... +14 in x
    far = [(x, y) for x, y in zip(xs, ys) if x > 5]
    assert far and all(3.5 <= y <= 9.5 for _, y in far)


def test_a_flipped_and_swapped_calibration_moves_the_corner_with_it():
    flipped = ScaleFlip('flip', CAMERA, GALVO, pixel_size=(0.5, 0.5), origin=(32.0, 32.0), swap_xy=True,
                        invert=(True, False))
    affine = grid_affine(flipped, (64, 64))
    # camera pixel (0, 0): out = (-16, -16); swapped -> (-16, -16); invert column 0 -> (16, -16)
    assert affine.apply([[0, 0]])[0] == pytest.approx([16.0, -16.0])
    plan, record = plan_from_overview(_overview(), flipped, devices=('Y', 'X'), setup_info=SETUP,
                                      dwell_s=DWELL, margin_px=0)
    assert record['summary']['pixels_scanned'] == 6 * 8 + 10 * 10 and plan.field_shape == (64, 64)


def test_the_scan_pixel_resamples_the_mask_nearest_neighbour_and_the_margin_dilates_it():
    mask = np.zeros((8, 8), bool)
    mask[2:4, 2:4] = True
    affine = grid_affine(ScaleFlip('s', CAMERA, GALVO, pixel_size=(1.0, 1.0)), mask.shape)
    fine, first, grid = scanner_mask(mask, affine, 0.5, 0)
    assert grid['shape'] == [16, 16] and fine.sum() == 4 * mask.sum() and first == pytest.approx((-0.25, -0.25))
    grown, _, _ = scanner_mask(mask, affine, 1.0, 1)
    assert grown.sum() == 16 and grown[1:5, 1:5].all()


def test_limits_and_bounds_are_what_the_engine_reads():
    limits, bounds = scanner_limits(SETUP, ('X', 'Y'))
    props = SETUP_DICT['positioners']['X']['managerProperties']
    assert limits['X'] == {'maxVelocityUmPerUs': props['maxVelocityUmPerUs'], 'maxAccelerationUmPerUs2': props['maxAccelerationUmPerUs2']}
    assert bounds['X'] == (props['minVolt'] * props['conversionFactor'], props['maxVolt'] * props['conversionFactor'])
    with pytest.raises(ScanRegionsError, match='no positioner'):
        scanner_limits(SETUP, ('X', 'Q'))


def test_refusals_carry_their_reasons():
    with pytest.raises(ScanRegionsError, match='no region'):
        plan_from_overview(np.zeros((8, 8), np.uint8), CALIBRATION, devices=('Y', 'X'), setup_info=SETUP, dwell_s=DWELL)
    with pytest.raises(ScanRegionsError, match='2-D'):
        mask_of(np.ones((2, 3, 4)))
    with pytest.raises(ScanRegionsError, match='maxVelocityUmPerUs'):     # the planner's own message passes through
        _plan(dwell_s=1e-7)
    with pytest.raises(ScanRegionsError, match='beyond what the scanners may reach'):
        narrow = json.loads(json.dumps(SETUP_DICT))
        for name in ('X', 'Y'):
            narrow['positioners'][name]['managerProperties'].update(minVolt=-4, maxVolt=4)    # +-20 um
        _plan(setup_info=SetupInfo.from_json(json.dumps(narrow), infer_missing=True))   # overshoot ~ speed^2 / maxAccelerationUmPerUs2
    with pytest.raises(ScanRegionsError, match='not an affine'):
        class Curved:
            id, source_frame, target_frame = 'curved', CAMERA, GALVO

            def apply(self, points, context=None):
                return np.asarray(points, float) ** 2
        grid_affine(Curved(), (8, 8))
