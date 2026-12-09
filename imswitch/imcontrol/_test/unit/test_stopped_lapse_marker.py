"""Which lapses RecordingController marks as stopped gracefully, and how.

A timelapse whose graceful stop (the common Stop's first stage, a series' own
Stop) ended it before its last timepoint gets the lapse-level outcome on every
item it recorded; a lapse that ran to its end, was stopped now (REC off) or
failed does not. The items are found by their manager sessions' locators.
"""
from types import SimpleNamespace

import pytest

import inspect
from imswitch.imcontrol.controller.controllers.RecordingController import RecordingController
from imswitch.imcontrol.model import RecMode


def _controller(monkeypatch, *, mode=RecMode.ScanLapse, total=4, points=2,
                graceful=True):
    marked = []
    monkeypatch.setattr(
        'imswitch.imcontrol.model.managers.recording_annotation.annotate_recorded_item',
        lambda path, group, attrs: marked.append((path, group, dict(attrs))) or 1)
    locators = {g: {'Camera': SimpleNamespace(path=f'/rec/file{g}.hdf5', group=f'scan{g}/Camera')}
                for g in range(points)}
    ctrl = RecordingController.__new__(RecordingController)
    ctrl.__dict__.update(
        recMode=mode, lapseTotal=total, _lapseGenerations=list(range(points)),
        _lapseStoppedGracefully=graceful,
        _master=SimpleNamespace(recordingManager=SimpleNamespace(
            payloadLocators=lambda g: locators[g])),
        _RecordingController__logger=SimpleNamespace(
            info=lambda *a, **k: None, error=lambda *a, **k: None),
    )
    return ctrl, marked


@pytest.mark.parametrize('mode', [RecMode.ScanLapse, RecMode.CameraLapse])
def test_a_gracefully_stopped_lapse_marks_every_item(monkeypatch, mode):
    ctrl, marked = _controller(monkeypatch, mode=mode)
    RecordingController._markGracefullyStoppedLapse(ctrl, failed=False)
    assert [(path, group) for path, group, _ in marked] == [
        ('/rec/file0.hdf5', 'scan0/Camera'), ('/rec/file1.hdf5', 'scan1/Camera')]
    assert marked[0][2] == {
        'recording:lapse_completion_outcome': 'stopped_early',
        'recording:actual_timepoints': 2,
        'recording:stop_kind': 'graceful',
    }
    assert ctrl._lapseGenerations == [] and ctrl._lapseStoppedGracefully is False


@pytest.mark.parametrize('case', ['now', 'failed', 'ran-to-its-end', 'not-a-lapse'])
def test_other_ends_are_not_marked(monkeypatch, case):
    ctrl, marked = _controller(
        monkeypatch, graceful=case != 'now',
        points=4 if case == 'ran-to-its-end' else 2,
        mode=RecMode.SpecFrames if case == 'not-a-lapse' else RecMode.ScanLapse)
    RecordingController._markGracefullyStoppedLapse(ctrl, failed=case == 'failed')
    assert marked == []


def test_the_immediate_stops_clear_a_graceful_request():
    # REC off and a scan stopped now end the lapse now, whatever a graceful
    # stop asked before them (the e2e side: test_common_stop).
    for name in ('toggleREC', '_endForStoppedScan'):
        assert '_lapseStoppedGracefully = False' in inspect.getsource(
            getattr(RecordingController, name))
