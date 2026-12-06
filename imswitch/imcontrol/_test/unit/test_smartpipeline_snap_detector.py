"""A pipeline's ``snap`` records from the detector its step names, whatever
the Recording panel has selected, and says which one it recorded; a
detector that is absent, or that has no frame, fails the action."""
import types

import numpy as np
import pytest

from imswitch.imcontrol.model.smartpipeline.live_actions import SnapAdapter
from imswitch.imcontrol.model.smartpipeline.ports import ActionRequest

pytest.importorskip("qtpy")
from imswitch.imcontrol.controller.controllers.RecordingController import RecordingController  # noqa: E402
from imswitch.imcontrol.controller.controllers.SmartPipelineController import (  # noqa: E402
    SmartPipelineController,
)
from imswitch.imcontrol.model.managers.RecordingManager import RecordingManager, SaveFormat, SaveMode  # noqa: E402
from imswitch.imcontrol.model.managers.detectors.DetectorManager import RawFrameUnavailableError  # noqa: E402


class _Camera:
    def __init__(self, name, value, *, deferred=False):
        self.name, self._value, self._deferred = name, value, deferred

    def getLatestFrameShared(self, is_save=False):
        if self._deferred:
            raise RawFrameUnavailableError(f"{self.name}: no completed frame")
        return np.full((4, 4), self._value, np.uint16)


class _Detectors:
    def __init__(self, *cameras):
        self._cameras = {c.name: c for c in cameras}
        self.leased = []

    def __getitem__(self, name):
        return self._cameras[name]

    def getAllDeviceNames(self):
        return list(self._cameras)

    def acquire(self, names, purpose):
        self.leased.append(tuple(names))
        return tuple(names)

    def release(self, handle):
        pass


def _recording_panel(detectors, selected):
    """The Recording controller's snap, on a stand-in whose panel selects ``selected``."""
    manager = RecordingManager(detectors)
    widget = types.SimpleNamespace(getRecFolder=lambda: "", getSnapSaveMode=lambda: SaveMode.RAM.value,
                                   getSaveSnapFormat=lambda: SaveFormat.TIFF.value)
    panel = types.SimpleNamespace(
        _widget=widget, _master=types.SimpleNamespace(recordingManager=manager, detectorsManager=detectors),
        _commChannel=types.SimpleNamespace(sharedAttrs=types.SimpleNamespace(getHDF5Attributes=lambda: {})),
        updateRecAttrs=lambda isSnapping: None, getFileName=lambda: "f",
        getDetectorNamesToCapture=lambda: list(selected))
    panel.snap = lambda **kw: RecordingController.snap(panel, **kw)
    return panel


def _controller(detectors, recording):
    controller = types.SimpleNamespace(
        _master=types.SimpleNamespace(detectorsManager=detectors),
        _commChannel=types.SimpleNamespace(controllerRegistry=lambda: {"Recording": recording}))
    return lambda name: SmartPipelineController._snap(controller, name)


def _request(detector):
    return ActionRequest("sn", "snap", {"detector": detector}, [], "experiment", 1, 1)


def test_the_snap_records_the_detector_the_pipeline_names_not_the_panels_selection():
    detectors = _Detectors(_Camera("A", 1), _Camera("B", 2))
    recording = _recording_panel(detectors, selected=["A"])
    adapter = SnapAdapter(_controller(detectors, recording))
    completion = adapter.start(_request("B"), None)
    assert completion.outcome == "ok", completion.error
    assert detectors.leased == [("B",)]                                  # B's frame was taken, not A's
    assert completion.result["detector"] == "B" and completion.result["recorded"] == ["B"]
    # The panel's own snap still records what the panel selects.
    assert RecordingController.snap(recording) is True and detectors.leased[-1] == ("A",)


@pytest.mark.parametrize("detector, why", [("C", "no detector 'C'"), ("", "names no detector"),
                                           ("APD", "nothing was recorded")])
def test_a_snap_that_cannot_record_the_named_detector_fails(detector, why):
    detectors = _Detectors(_Camera("A", 1), _Camera("APD", 3, deferred=True))
    adapter = SnapAdapter(_controller(detectors, _recording_panel(detectors, selected=["A"])))
    completion = adapter.start(_request(detector), None)
    assert completion.outcome == "failed" and why in completion.error
    assert ("A",) not in detectors.leased                                # never fell back to the panel's choice


def test_arming_refuses_a_snap_without_a_detector_of_the_setup():
    adapter = SnapAdapter(lambda name: [name], detectors=lambda: ["A", "B"])
    assert adapter.problems({"detector": "B"}) == []
    assert "no detector 'C'" in adapter.problems({"detector": "C"})[0]
    assert "names no detector" in adapter.problems({"detector": ""})[0]
