"""TransformedVolume: a stack being filled is transformed plane by plane, and
always equals the whole stack transformed."""
import numpy as np
import pytest

from imswitch.imcontrol.controller.display_transform import (
    DisplayTransform, TransformedVolume, apply_display_transform,
)

pytestmark = pytest.mark.nohardware

TRANSFORMS = [DisplayTransform(flip_x=True), DisplayTransform(rotation=90),
              DisplayTransform(rotation=270, flip_y=True)]


def test_filling_plane_by_plane_matches_the_whole_transform():
    for transform in TRANSFORMS:
        buffer = np.zeros((4, 6, 5), np.uint16)
        volume = TransformedVolume()
        rng = np.random.default_rng(0)
        for z in range(4):
            for y in range(6):
                buffer[z, y] = rng.integers(1, 100, 5)
                shown, scale = volume.apply(buffer[...], (2.0, 0.1, 0.3), transform, (z,))
                expected, expectedScale = apply_display_transform(buffer, (2.0, 0.1, 0.3), transform)
                np.testing.assert_array_equal(shown, expected)
                assert list(scale) == list(expectedScale)


def test_planes_finished_between_two_frames_are_caught_up():
    transform = DisplayTransform(flip_x=True)
    buffer = np.zeros((5, 4, 4), np.uint16)
    volume = TransformedVolume()
    volume.apply(buffer, None, transform, (0,))
    buffer[0:4] = 7                                # planes 0..3 written in one interval
    shown, _ = volume.apply(buffer, None, transform, (3,))
    np.testing.assert_array_equal(shown, apply_display_transform(buffer, None, transform)[0])


def test_only_the_written_planes_are_transformed():
    transform = DisplayTransform(flip_x=True)
    buffer = np.zeros((6, 4, 4), np.uint16)
    volume = TransformedVolume()
    first, _ = volume.apply(buffer, None, transform, (2,))
    buffer[5] = 9                                   # a plane the scan does not report
    shown, _ = volume.apply(buffer, None, transform, (3,))
    assert shown is first and shown[5].max() == 0   # kept, not recomputed


@pytest.mark.parametrize('change', ['new buffer', 'back to plane 0', 'no plane'])
def test_anything_else_transforms_the_whole_stack(change):
    transform = DisplayTransform(flip_x=True)
    buffer = np.zeros((3, 4, 4), np.uint16)
    volume = TransformedVolume()
    volume.apply(buffer, None, transform, (2,))
    buffer[:] = 5
    if change == 'new buffer':
        frame, plane = buffer.copy(), (2,)
    elif change == 'back to plane 0':
        frame, plane = buffer, (0,)
    else:
        frame, plane = buffer, None
    shown, _ = volume.apply(frame, None, transform, plane)
    assert shown.min() == 5


def test_two_d_frames_and_the_identity_are_unchanged():
    volume = TransformedVolume()
    image = np.arange(12).reshape(3, 4)
    shown, _ = volume.apply(image, (1.0, 1.0), DisplayTransform(flip_x=True), None)
    np.testing.assert_array_equal(shown, image[:, ::-1])
    stack = np.zeros((2, 3, 4))
    shown, _ = volume.apply(stack, None, DisplayTransform(), (1,))
    assert shown is stack
