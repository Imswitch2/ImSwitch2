"""Each scan-timelapse timepoint records the settings it was acquired with.

The shared attributes (laser powers, stage positions, detector parameters) are
read again for every point, as the camera timelapse does; a point never
inherits the snapshot taken at the first one.
"""
import types

from imswitch.imcontrol.controller.controllers.RecordingController import (
    RecordingController,
)
from imswitch.imcontrol.model import RecMode


class _SharedAttrs:
    def __init__(self):
        self.power = 10.0

    def getHDF5Attributes(self):
        return {'Laser:488:Value': self.power}


def _lapseController(sharedAttrs, *, positioned=None):
    started = []
    ctrl = types.SimpleNamespace(
        recMode=RecMode.ScanLapse,
        stopRequested=False,
        lapseCurrent=0,
        lapseTotal=3,
        savename='/tmp/rec/lapse',
        _recordingScanSource=None,
        recordingArgs={
            'detectorNames': ['det'],
            'recMode': RecMode.ScanLapse,
            'savename': '/tmp/rec/lapse',
            'attrs': {'det': {}},
            'singleLapseFile': True,
        },
        _widget=types.SimpleNamespace(isRecButtonChecked=lambda: True),
        _commChannel=types.SimpleNamespace(sharedAttrs=sharedAttrs),
        _master=types.SimpleNamespace(
            recordingManager=types.SimpleNamespace(record=False)),
    )
    ctrl._preflightNewScanRequest = lambda: True
    ctrl._applyScanGeometryToRecordingArgs = lambda: True
    ctrl._notifyScanStarting = lambda: None
    ctrl._waitForManagerArm = lambda: True
    ctrl._requestScanStart = lambda isFirst, keepGoing: True

    def startManagerRecording():
        started.append({k: dict(v) for k, v in ctrl.recordingArgs['attrs'].items()})
        return True

    ctrl._startManagerRecording = startManagerRecording
    ctrl.nextLapse = types.MethodType(RecordingController.nextLapse, ctrl)
    if positioned is not None:
        ctrl._positionedAttributes = positioned
        ctrl._awaitPositioning = lambda: True
        ctrl._applyPositionedAttributes = types.MethodType(
            RecordingController._applyPositionedAttributes, ctrl)
    return ctrl, started


def _legacy(attrs):
    """The attributes without the participants block every file now carries
    (``test_recording_participants.py`` pins the block itself)."""
    return {key: value for key, value in attrs.items()
            if not str(key).startswith('Participants:')}


def test_every_scan_lapse_timepoint_records_the_settings_current_at_that_point():
    sharedAttrs = _SharedAttrs()
    ctrl, started = _lapseController(sharedAttrs)

    for index, power in enumerate((10.0, 50.0, 20.0)):
        sharedAttrs.power = power          # changed by the operator between points
        ctrl.lapseCurrent = index
        assert ctrl.nextLapse() is True

    assert [a['det']['Laser:488:Value'] for a in started] == [10.0, 50.0, 20.0]


def test_a_positioned_lapse_point_adds_its_own_attributes_to_the_current_ones():
    sharedAttrs = _SharedAttrs()
    ctrl, started = _lapseController(sharedAttrs, positioned={'Tile:Index': 0})

    assert ctrl.nextLapse() is True
    sharedAttrs.power = 50.0
    ctrl._positionedAttributes = {'Tile:Index': 1}
    ctrl.lapseCurrent = 1
    assert ctrl.nextLapse() is True

    assert [{name: _legacy(attrs) for name, attrs in point.items()}
            for point in started] == [
        {'det': {'Laser:488:Value': 10.0, 'Tile:Index': 0}},
        {'det': {'Laser:488:Value': 50.0, 'Tile:Index': 1}},
    ]
