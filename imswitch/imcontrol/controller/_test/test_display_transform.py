import numpy as np

from imswitch.imcontrol.model.SetupInfo import DetectorInfo
from imswitch.imcontrol.controller.display_transform import (
    DisplayTransform,
    apply_display_transform,
    display_transform_of,
)


def test_display_transform_rotation_swaps_last_axes_and_scale():
    image = np.array([[1, 2, 3], [4, 5, 6]])

    transformed, scale = apply_display_transform(
        image,
        [0.2, 0.5],
        DisplayTransform(rotation=90),
    )

    np.testing.assert_array_equal(transformed, np.array([[3, 6], [2, 5], [1, 4]]))
    assert scale == [0.5, 0.2]
    assert transformed.flags.c_contiguous


def test_display_transform_flips_after_rotation():
    image = np.array([[1, 2, 3], [4, 5, 6]])

    transformed, scale = apply_display_transform(
        image,
        [1.0, 1.0],
        DisplayTransform(rotation=180, flip_x=True, flip_y=True),
    )

    np.testing.assert_array_equal(transformed, image)
    assert scale == [1.0, 1.0]


def test_display_transform_applies_over_last_two_axes_for_stacks():
    image = np.arange(2 * 2 * 3).reshape(2, 2, 3)

    transformed, scale = apply_display_transform(
        image,
        [2.0, 0.2, 0.5],
        DisplayTransform(rotation=90, flip_x=True),
    )

    expected = np.flip(np.rot90(image, k=1, axes=(-2, -1)), axis=-1)
    np.testing.assert_array_equal(transformed, expected)
    assert scale == [2.0, 0.5, 0.2]


def _detector(**kwargs):
    return DetectorInfo(managerName="MockDetector", forAcquisition=True, **kwargs)


def test_display_transform_reads_the_detector_fields():
    info = _detector(displayRotation=270, displayFlipX=True)

    assert display_transform_of(info) == DisplayTransform(rotation=270, flip_x=True, flip_y=False)
    assert display_transform_of(_detector()) == DisplayTransform()
    assert display_transform_of(None) == DisplayTransform()


def test_format_1_display_orientation_reaches_the_transform():
    """Flat (strings too) and nested ``managerProperties`` spellings are lifted
    to the detector fields by the upgrade; only those fields are read."""
    flat = _detector(managerProperties={
        "displayRotation": "270", "displayFlipX": "true", "displayFlipY": False})
    nested = _detector(managerProperties={
        "displayTransform": {"rotation": 90, "flipX": False, "flipY": "yes"}})

    assert display_transform_of(flat) == DisplayTransform(rotation=270, flip_x=True, flip_y=False)
    assert display_transform_of(nested) == DisplayTransform(rotation=90, flip_x=False, flip_y=True)
    assert "displayRotation" not in flat.managerProperties
    assert "displayTransform" not in nested.managerProperties


def test_display_transform_ignores_manager_properties_of_a_plain_object():
    from types import SimpleNamespace
    info = SimpleNamespace(managerProperties={"displayRotation": 90})
    assert display_transform_of(info) == DisplayTransform()


def test_display_transform_rejects_non_right_angle_rotation():
    assert display_transform_of(_detector(displayRotation=45)) == DisplayTransform()
