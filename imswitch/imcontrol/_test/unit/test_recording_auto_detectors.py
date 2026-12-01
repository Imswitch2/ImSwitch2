"""Recording panel detector mode -4, "Auto (detectors that are acquiring)".

The set is the acquisition detectors holding a lease; with none, those ticked
under "Acquire with"; with nothing readable, the current detector. It is
resolved once per recording and never empty. Simulated: no hardware.
"""

from types import SimpleNamespace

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
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class FakeDetectors:
    def __init__(self, acquisition=('A', 'B', 'C'), other=('Aux',), current='A'):
        self.sub = {n: SimpleNamespace(name=n, forAcquisition=True) for n in acquisition}
        self.sub.update({n: SimpleNamespace(name=n, forAcquisition=False) for n in other})
        self.leased = set()
        self.selected = set(acquisition)
        self.current = current

    def execOnAll(self, func, *, condition=None):
        return {n: func(m) for n, m in self.sub.items() if condition is None or condition(m)}

    def isDetectorLeased(self, name):
        return name in self.leased

    def getSelectedDetectors(self):
        return set(self.selected)

    def getCurrentDetectorName(self):
        return self.current


class FakeWidget:
    def __init__(self, mode=-4):
        self.mode = mode

    def getDetectorMode(self):
        return self.mode


def make(detectors=None, mode=-4, **state):
    detectors = detectors or FakeDetectors()
    ctrl = RecordingController.__new__(RecordingController)
    ctrl.__dict__.update({
        '_widget': FakeWidget(mode),
        '_master': SimpleNamespace(detectorsManager=detectors),
        '_seriesRequest': None,
        **state,
    })
    return ctrl, detectors


def test_leased_subset_is_chosen_in_manager_order():
    ctrl, det = make()
    det.leased = {'C', 'A'}
    assert ctrl.getDetectorNamesToCapture() == ['A', 'C']


def test_nothing_leased_uses_acquire_with_selection():
    ctrl, det = make()
    det.selected = {'B', 'C'}
    assert ctrl.getDetectorNamesToCapture() == ['B', 'C']


def test_nothing_readable_falls_back_to_current_detector():
    ctrl, det = make()
    det.selected = set()
    det.current = 'B'
    assert ctrl.getDetectorNamesToCapture() == ['B']

    def broken():
        raise RuntimeError('no view')
    det.getSelectedDetectors = broken
    assert ctrl.getDetectorNamesToCapture() == ['B']


@pytest.mark.parametrize('leased,selected', [
    (set(), set()), ({'A'}, set()), (set(), {'B'}), ({'Aux'}, {'Aux'}),
])
def test_never_empty(leased, selected):
    ctrl, det = make()
    det.leased, det.selected = leased, selected
    assert ctrl.getDetectorNamesToCapture()


def test_detectors_not_for_acquisition_are_excluded():
    ctrl, det = make()
    det.leased = {'Aux', 'B'}
    assert ctrl.getDetectorNamesToCapture() == ['B']
    det.leased = set()
    det.selected = {'Aux'}
    assert ctrl.getDetectorNamesToCapture() == ['A']  # falls to current detector


def test_set_is_kept_while_the_recording_runs():
    ctrl, det = make(_recordingOperationActive=True, _autoDetectorChoice=None)
    det.leased = {'A', 'B'}
    first = ctrl.getDetectorNamesToCapture()
    assert first == ['A', 'B']
    # The recording leases C as well and live view drops B.
    det.leased = {'A', 'C'}
    assert ctrl.getDetectorNamesToCapture() == first
    # Ended: the next call resolves afresh.
    ctrl._recordingOperationActive = False
    ctrl._autoDetectorChoice = None
    assert ctrl.getDetectorNamesToCapture() == ['A', 'C']


def test_preview_calls_outside_a_recording_are_not_cached():
    ctrl, det = make()
    det.leased = {'A'}
    assert ctrl.getDetectorNamesToCapture() == ['A']
    det.leased = {'B'}
    assert ctrl.getDetectorNamesToCapture() == ['B']
    assert ctrl.__dict__.get('_autoDetectorChoice') is None


def test_scan_series_keeps_its_own_detectors():
    ctrl, det = make(_seriesRequest=SimpleNamespace(detectorNames=['C']))
    det.leased = {'A'}
    assert ctrl.getDetectorNamesToCapture() == ['C']


def test_other_modes_are_unchanged():
    ctrl, det = make(mode=-2)
    det.leased = {'A'}
    assert ctrl.getDetectorNamesToCapture() == ['A', 'B', 'C']
    ctrl._widget.mode = -1
    assert ctrl.getDetectorNamesToCapture() == ['A']


def test_mode_offered_only_with_several_detectors(qapp):
    widget = RecordingWidget(options=Options(setupFileName="mock.json"))
    widget.setDetectorList({'A': 'MOCK'})
    assert [widget.detectorModeList.itemData(i)
            for i in range(widget.detectorModeList.count())] == [-1]
    widget.deleteLater()

    widget = RecordingWidget(options=Options(setupFileName="mock.json"))
    widget.setDetectorList({'A': 'MOCK', 'B': 'MOCK'})
    combo = widget.detectorModeList
    assert [combo.itemData(i) for i in range(combo.count())] == [-1, -4, -2, -3]
    assert combo.itemText(1) == 'Auto (detectors that are acquiring)'
    assert 'Acquire with' in combo.itemData(1, 3)  # tooltip role
    widget.setDetectorMode(-4)
    assert widget.getDetectorMode() == -4
    widget.deleteLater()


def test_single_file_option_visible_for_auto(qapp):
    widget = RecordingWidget(options=Options(setupFileName="mock.json"))
    widget.setDetectorList({'A': 'MOCK', 'B': 'MOCK'})
    ctrl, _ = make()
    ctrl._widget = widget
    shown = []
    widget.setMultiDetectorSingleFileVisible = shown.append
    for mode, expected in [(-1, False), (-4, True), (-2, True), (-3, True)]:
        widget.setDetectorMode(mode)
        ctrl.detectorChanged()
        assert shown[-1] is expected
    widget.deleteLater()


def test_scripting_api_accepts_auto(qapp):
    widget = RecordingWidget(options=Options(setupFileName="mock.json"))
    widget.setDetectorList({'A': 'MOCK', 'B': 'MOCK'})
    ctrl, _ = make()
    ctrl._widget = widget
    ctrl.setDetectorToRecord(-4)
    assert widget.getDetectorMode() == -4
    assert '-4' in RecordingController.setDetectorToRecord.__doc__
    widget.deleteLater()
