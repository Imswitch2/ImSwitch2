"""Where a point scan's pixels are: the shared rule (imcommon.model.scan_geometry)."""

import json

import pytest

from imswitch.imcommon.model import scan_geometry as sg


def _attrs(**overrides):
    attrs = {
        "ScanStage:target_device": json.dumps(["GalvoX", "GalvoY", "PiezoZ"]),
        "ScanStage:axis_length": json.dumps([10.0, 8.0, 0.0]),
        "ScanStage:axis_step_size": json.dumps([1.0, 1.0, 1.0]),
        "ScanStage:axis_centerpos": json.dumps([5.0, -2.0, 0.0]),
        "ScanStage:scan_axis_devices": json.dumps(["GalvoX", "GalvoY"]),
    }
    attrs.update(overrides)
    return attrs


def test_a_recording_gives_the_geometry_of_its_image():
    geometry, notes = sg.scan_geometry_from_attributes(_attrs(), (8, 10))
    fast, slow = geometry["axes"]
    assert (fast["device"], fast["count"], fast["step_um"]) == ("GalvoX", 10, 1.0)
    assert fast["first_um"] == pytest.approx(5.0 - 10 / 2 + 0.5)      # swept galvo: centre - L/2 + step/2
    assert (slow["device"], slow["count"]) == ("GalvoY", 8)
    assert slow["first_um"] == pytest.approx(-2.0 - 3.5)              # stepped: centre - (N-1)/2 * step
    assert notes == []                                                 # whole steps: both rules agree


def test_a_length_that_is_not_whole_steps_says_which_rule_it_assumed():
    geometry, notes = sg.scan_geometry_from_attributes(
        _attrs(**{"ScanStage:axis_length": json.dumps([10.4, 8.0, 0.0])}), (8, 10))
    assert len(notes) == 1 and "swept (galvo)" in notes[0]
    stepped, _ = sg.scan_geometry_from_attributes(
        _attrs(**{"ScanStage:axis_length": json.dumps([10.4, 8.0, 0.0])}), (8, 10), fast_axis_swept=False)
    assert stepped["axes"][0]["first_um"] != geometry["axes"][0]["first_um"]


def test_missing_metadata_and_wrong_shapes_are_refused_with_the_reason():
    attrs = _attrs()
    del attrs["ScanStage:axis_centerpos"]
    with pytest.raises(sg.ScanGeometryError, match="axis_centerpos"):
        sg.scan_geometry_from_attributes(attrs, (8, 10), label="scan.h5")
    with pytest.raises(sg.ScanGeometryError, match="does not fit the image"):
        sg.scan_geometry_from_attributes(_attrs(), (8, 11))
    with pytest.raises(sg.ScanGeometryError, match="2-D scan"):
        sg.scan_geometry_from_attributes(_attrs(**{"ScanStage:scan_axis_devices": json.dumps(["GalvoX"])}), (1, 10))


def test_a_snake_scan_is_refused():
    layout = {"traversal": [{"order": "alternating"}]}
    with pytest.raises(sg.ScanGeometryError, match="snake"):
        sg.scan_geometry_from_attributes(_attrs(**{"AcquisitionLayout:json": json.dumps(layout)}), (8, 10))


@pytest.mark.parametrize("name", ["GalvoX", "mockX", "MockGalvo", "piezo"])
def test_the_default_fast_axis_rule_is_the_scan_designers(name):
    from imswitch.imcontrol.model.signaldesigners.GalvoScanDesigner import is_smooth_scan_axis

    assert sg.default_fast_axis_swept(name) == is_smooth_scan_axis(name, None)


def test_imcontrol_uses_the_same_objects():
    from imswitch.imcontrol.model import scan_frame, scan_parameters

    assert scan_frame.FrameGeometry is sg.FrameGeometry
    assert scan_parameters.pixels_for_length_step is sg.pixels_for_length_step
