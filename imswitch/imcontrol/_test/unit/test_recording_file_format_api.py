"""``api.imcontrol.setRecFileFormat`` / ``getRecFileFormat``.

A script that reads back its own recording has to know the file format, and
until now only the snap format was reachable from a script: the recording
format was whatever the Recording widget last showed.
"""

import types

import pytest

pytest.importorskip("qtpy")
from qtpy import QtWidgets  # noqa: E402

from imswitch.imcontrol.controller.controllers.RecordingController import (  # noqa: E402
    RecordingController,
)
from imswitch.imcontrol.model import Options  # noqa: E402
from imswitch.imcontrol.view.widgets.RecordingWidget import RecordingWidget  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield app


@pytest.fixture
def controller(qapp):
    widget = RecordingWidget(options=Options(setupFileName="mock.json"))
    yield types.SimpleNamespace(_widget=widget)
    widget.deleteLater()


@pytest.mark.parametrize("name, expected", [("zarr", "ZARR"), ("TIFF", "TIFF"), ("hdf5", "HDF5")])
def test_set_then_get_round_trips_whatever_the_case(controller, name, expected):
    RecordingController.setRecFileFormat(controller, name)
    assert RecordingController.getRecFileFormat(controller) == expected
    assert controller._widget.saveFormatList.currentText() == expected


def test_an_unknown_format_is_refused_and_changes_nothing(controller):
    before = RecordingController.getRecFileFormat(controller)
    with pytest.raises(ValueError, match="HDF5, TIFF or ZARR"):
        RecordingController.setRecFileFormat(controller, "png")
    assert RecordingController.getRecFileFormat(controller) == before


def test_snaps_to_the_image_display_leave_the_recording_format_alone(controller):
    """Snaps sent only to the image display used to set the *recording*
    format to TIFF and lock it, although snaps have their own format."""
    from imswitch.imcontrol.model import SaveMode

    widget = controller._widget
    RecordingController.setRecFileFormat(controller, "ZARR")
    widget.setSnapSaveMode(SaveMode.RAM.value)
    RecordingController.snapSaveModeChanged(controller)
    assert RecordingController.getRecFileFormat(controller) == "ZARR"
    assert widget.isSaveFormatEditable() and not widget.saveSnapFormatList.isEnabled()
    RecordingController.setRecFileFormat(controller, "HDF5")     # a script may still change it
    assert RecordingController.getRecFileFormat(controller) == "HDF5"
    widget.setSnapSaveMode(SaveMode.Disk.value)
    RecordingController.snapSaveModeChanged(controller)
    assert widget.saveSnapFormatList.isEnabled()
