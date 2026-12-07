"""Recording panel detector mode -4, "Auto (detectors that are acquiring)".

The set is the acquisition detectors holding a lease; with none, those ticked
under "Acquire with"; with nothing readable, the current detector. It is
resolved once per recording and never empty. In a scan recording (Scan once,
Scan lapse) it is instead the detectors the scan drives: those gated in
``getNumCamTTL()`` plus scan-assembled ones. Simulated: no hardware.
"""

import logging
from types import SimpleNamespace

import pytest

pytest.importorskip("qtpy")
from qtpy import QtWidgets  # noqa: E402

from imswitch.imcontrol.controller.controllers.RecordingController import (  # noqa: E402
    RecordingController,
)
from imswitch.imcontrol.model.managers.RecordingManager import RecMode  # noqa: E402
from imswitch.imcontrol.model import Options  # noqa: E402
from imswitch.imcontrol.view.widgets.RecordingWidget import RecordingWidget  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class FakeDetectors:
    def __init__(self, acquisition=('A', 'B', 'C'), other=('Aux',), current='A',
                 point=()):
        self.sub = {n: SimpleNamespace(name=n, forAcquisition=True) for n in acquisition}
        for n in point:
            self.sub[n].isScanDriven = True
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


# ---- scan recording: Auto = the detectors the scan drives -------------------

CAMS = dict(acquisition=('CAM', 'CAM2 - Right port', 'APD'), point=('APD',),
            current='CAM')


def scan_make(gated=None, mode=RecMode.ScanOnce, source=True, **detector_kw):
    """A controller in a running scan recording whose source answers
    ``getNumCamTTL()`` with ``gated`` (``source=False``: not known yet,
    ``source=None``: a source without the query)."""
    detectors = FakeDetectors(**{**CAMS, **detector_kw})
    if source is True:
        source = SimpleNamespace(getNumCamTTL=lambda: dict(gated or {}))
    elif source is None:
        source = SimpleNamespace()
    ctrl, _ = make(
        detectors, recMode=mode, _recordingOperationActive=True,
        _autoDetectorChoice=None, _recordingScanSource=source or None,
        _awaitingScanSourceArm=False,
        _widget=FakeWidget(-4),
    )
    return ctrl, detectors


def test_reviewers_case_two_cameras_live_scan_gates_one():
    ctrl, det = scan_make({'CAM': 1}, acquisition=('CAM', 'CAM2 - Right port'),
                          point=())
    det.leased = {'CAM', 'CAM2 - Right port'}
    assert ctrl.getDetectorNamesToCapture() == ['CAM']
    names, rule = ctrl._autoDetectorChoice
    assert names == ['CAM']
    assert rule == ('the scan drives them; left out (live, not part of the '
                    'scan): CAM2 - Right port')


def test_gated_camera_plus_scan_assembled_point_detector():
    ctrl, det = scan_make({'CAM': 2})
    det.leased = {'CAM', 'CAM2 - Right port'}
    assert ctrl.getDetectorNamesToCapture() == ['CAM', 'APD']  # manager order
    assert 'CAM2 - Right port' in ctrl._autoDetectorChoice[1]


def test_scan_lapse_keeps_the_same_set_for_every_timepoint():
    ctrl, det = scan_make({'CAM': 1}, mode=RecMode.ScanLapse,
                          acquisition=('CAM', 'CAM2 - Right port'), point=())
    det.leased = {'CAM', 'CAM2 - Right port'}
    first = ctrl.getDetectorNamesToCapture()
    det.leased = {'CAM2 - Right port'}  # the recording's own leases change
    for _ in range(3):
        assert ctrl.getDetectorNamesToCapture() == first == ['CAM']


def test_scan_lapse_finds_its_source_before_the_first_timepoint():
    ctrl, det = scan_make({'CAM': 1}, mode=RecMode.ScanLapse, source=False,
                          acquisition=('CAM', 'CAM2 - Right port'), point=())
    ctrl._scanSourceForFilenamePreview = lambda: SimpleNamespace(
        getNumCamTTL=lambda: {'CAM': 1})
    det.leased = {'CAM', 'CAM2 - Right port'}
    assert ctrl.getDetectorNamesToCapture() == ['CAM']


@pytest.mark.parametrize('source,why', [
    (None, 'cannot say which detectors it drives'),
    (False, 'not known yet'),
])
def test_source_that_cannot_say_falls_back_and_says_so(source, why):
    ctrl, det = scan_make(source=source, acquisition=('A', 'B'), point=(),
                          current='A')
    ctrl._scanSourceForFilenamePreview = lambda: None
    det.leased = {'B'}
    assert ctrl.getDetectorNamesToCapture() == ['B']
    rule = ctrl._autoDetectorChoice[1]
    assert why in rule and rule.endswith('they hold an acquisition lease')
    det.leased = set()
    ctrl._autoDetectorChoice = None
    assert ctrl.getDetectorNamesToCapture() == ['A', 'B']
    assert why in ctrl._autoDetectorChoice[1]


def test_source_awaiting_arm_is_not_known_yet():
    ctrl, det = scan_make({'CAM': 1}, acquisition=('A', 'B'), point=())
    ctrl._awaitingScanSourceArm = True
    det.leased = {'B'}
    assert ctrl.getDetectorNamesToCapture() == ['B']
    assert 'not known yet' in ctrl._autoDetectorChoice[1]


def test_failing_query_falls_back():
    def broken():
        raise RuntimeError('bad scan')
    ctrl, det = scan_make(source=SimpleNamespace(getNumCamTTL=broken),
                          acquisition=('A', 'B'), point=())
    ctrl._RecordingController__logger = logging.getLogger('test')
    det.leased = {'A'}
    assert ctrl.getDetectorNamesToCapture() == ['A']
    assert 'could not say' in ctrl._autoDetectorChoice[1]


def test_scan_driving_no_acquisition_detector_is_refused():
    ctrl, det = scan_make({}, acquisition=('CAM', 'CAM2 - Right port'), point=())
    det.leased = {'CAM', 'CAM2 - Right port'}
    with pytest.raises(ValueError) as error:
        ctrl.getDetectorNamesToCapture()
    message = str(error.value)
    assert 'Auto found no detector driven by this scan' in message
    assert 'TTL cycle' in message and 'explicitly' in message
    assert 'non-scan mode' in message
    assert ctrl._autoDetectorChoice is None


def test_gated_camera_with_no_pulse_is_not_driven():
    # declared_pulses_per_position refuses a gated camera with 0 pulses:
    # nothing would be recorded for it, so Auto does not pick it either.
    ctrl, det = scan_make({'CAM': 0, 'CAM2 - Right port': 1},
                          acquisition=('CAM', 'CAM2 - Right port'), point=())
    det.leased = {'CAM', 'CAM2 - Right port'}
    assert ctrl.getDetectorNamesToCapture() == ['CAM2 - Right port']
    ctrl, det = scan_make({'CAM': 0}, acquisition=('CAM',), point=())
    with pytest.raises(ValueError):
        ctrl.getDetectorNamesToCapture()


def test_scan_assembled_detector_alone_is_enough():
    ctrl, det = scan_make({}, acquisition=('CAM', 'APD'), point=('APD',))
    det.leased = {'CAM'}
    assert ctrl.getDetectorNamesToCapture() == ['APD']
    assert 'left out (live, not part of the scan): CAM' in ctrl._autoDetectorChoice[1]


def test_detector_not_for_acquisition_is_never_chosen_in_a_scan():
    ctrl, det = scan_make({'CAM': 1, 'Aux': 1}, acquisition=('CAM',), point=())
    det.leased = {'CAM', 'Aux'}
    assert ctrl.getDetectorNamesToCapture() == ['CAM']
    assert 'Aux' not in ctrl._autoDetectorChoice[1]


@pytest.mark.parametrize('mode', [RecMode.SpecFrames, RecMode.SpecTime,
                                  RecMode.CameraLapse, RecMode.UntilStop])
def test_non_scan_modes_keep_the_lease_rule(mode):
    ctrl, det = scan_make({'CAM': 1}, mode=mode,
                          acquisition=('CAM', 'CAM2 - Right port'), point=())
    det.leased = {'CAM', 'CAM2 - Right port'}
    assert ctrl.getDetectorNamesToCapture() == ['CAM', 'CAM2 - Right port']
    assert ctrl._autoDetectorChoice[1] == 'they hold an acquisition lease'


def test_scan_rule_applies_only_while_a_recording_runs():
    ctrl, det = scan_make({}, acquisition=('A', 'B'), point=())
    ctrl._recordingOperationActive = False
    det.leased = {'B'}
    assert ctrl.getDetectorNamesToCapture() == ['B']  # a preview never raises
