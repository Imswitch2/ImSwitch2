"""The SimplePointScan controller on the simulated NI-DAQ (plan P1, D3-D6).

A real MasterController on ``galvo_apd_simple_mock_scan_setup.json`` (two
APDs, three gated lasers, simulated NI-DAQ), the real controller and the real
panel -- everything but the napari main window, whose OpenGL cannot run
offscreen. Scans really run: the tests count NI-DAQ iterations and run ends.
"""
import copy
import dataclasses
import time

import numpy as np
import pytest
from qtpy import QtTest

from imswitch import imcontrol
from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.imcontrol._test import optionsBasic
from imswitch.imcontrol.controller.CommunicationChannel import CommunicationChannel
from imswitch.imcontrol.controller.MasterController import MasterController
from imswitch.imcontrol.controller.basecontrollers import (
    ComponentStateApplyMode,
    ImConWidgetControllerFactory,
)
from imswitch.imcontrol.controller.controllers.ScanControllerAdvanced import (
    ScanControllerAdvanced,
)
from imswitch.imcontrol.controller.controllers.ScanControllerSimplePointScan import (
    ScanControllerSimplePointScan,
)
from imswitch.imcontrol.model.scan_frame import frame_geometry_of
from imswitch.imcontrol.model.scan_parameters import AdvancedScanParameterSerializer
from imswitch.imcontrol.model.simple_scan import AxisRegion, plan_to_dicts
from imswitch.imcontrol.view import ViewSetupInfo
from imswitch.imcontrol.view.widgets.ScanWidgetAdvanced import ScanWidgetAdvanced
from imswitch.imcontrol.view.widgets.ScanWidgetSimplePointScan import (
    ScanWidgetSimplePointScan,
)

SETUP = ('imswitch/_data/user_defaults/imcontrol_setups/mock/point_scanning/'
         'galvo_apd_simple_mock_scan_setup.json')


class _Main:
    def __init__(self):
        self.controllers = {}
        self._moduleCommChannel = ModuleCommunicationChannel()
        self._moduleCommChannel.register(imcontrol)


class Rig:
    def __init__(self, setupText=None, viewer=None):
        self.setup = ViewSetupInfo.from_json(setupText or open(SETUP).read())
        self.main = _Main()
        self.channel = CommunicationChannel(self.main, self.setup)
        self.master = MasterController(self.setup, self.channel, self.main._moduleCommChannel)
        self.factory = ImConWidgetControllerFactory(
            self.setup, self.master, self.channel, self.main._moduleCommChannel
        )
        # The Scan dock, and its simple page (what most tests click on).
        self.panel = ScanWidgetSimplePointScan(optionsBasic, napariViewer=viewer)
        self.widget = self.panel.view
        self.scan = self.factory.createController(ScanControllerSimplePointScan, self.panel)
        self.main.controllers['Scan'] = self.scan
        self.events = []
        for name in ('sigScanStarting', 'sigScanDone', 'sigScanEnded'):
            getattr(self.channel, name).connect(
                lambda *a, n=name: self.events.append(n))
        # One NI-DAQ completion per iteration; the channel's sigScanDone fires
        # once per run in Live mode.
        self.master.nidaqManager.sigScanDone.connect(
            lambda *a: self.events.append('iteration'))
        self.rejections = []
        self.channel.sigScanRequestRejected.connect(self.rejections.append)

    def count(self, name):
        return self.events.count(name)

    def waitForEnd(self, timeoutS=20.0):
        deadline = time.monotonic() + timeoutS
        while time.monotonic() < deadline and 'sigScanEnded' not in self.events:
            QtTest.QTest.qWait(50)
        return 'sigScanEnded' in self.events

    def close(self):
        try:
            self.factory.closeAllCreatedControllers(waitTimeoutS=5.0)
        finally:
            self.master.closeEvent()


@pytest.fixture
def rig(qtbot):
    rig = Rig()
    yield rig
    rig.close()


def _edit(rig, **changes):
    plan = dataclasses.replace(rig.scan._simple()['acquisition'], **changes)
    rig.widget.sigAcquisitionEdited.emit(plan)
    return rig.scan._simple()['acquisition']


# ---------------------------------------------------------------------------
# What the panel opens with
# ---------------------------------------------------------------------------

def test_the_overview_is_planned_within_budget_and_the_scanners_range(rig):
    overview = rig.scan._simple()['overview']
    assert overview.met is True
    assert overview.estimate_s <= 1.0
    # 60 µm unless the panel's slider says otherwise; the mock reaches 100
    assert overview.field_um == pytest.approx(60.0, abs=0.5)
    assert overview.note == ''
    assert overview.pixels * overview.step_um == pytest.approx(overview.field_um)
    assert overview.dwell_s == pytest.approx(
        rig.scan._scanLimits().min_dwell_s('X', overview.step_um))
    assert rig.widget.overviewButton.isChecked()
    assert 'Field 59.9' in rig.widget.overviewLabel.text()
    assert rig.widget.overviewSizeLabel.text() == '60 µm'
    assert rig.widget.overviewSizeMaxLabel.text() == '100 µm'


def _settleOverview(rig):
    QtTest.QTest.qWait(rig.scan._overviewTimer.interval() + 100)


def test_the_size_slider_sets_the_overview(rig):
    rig.widget.sigOverviewFieldChanged.emit(20.0)
    _settleOverview(rig)

    overview = rig.scan._simple()['overview']
    assert overview.field_um == pytest.approx(20.0, abs=0.3)
    assert overview.met is True and overview.estimate_s <= 1.0
    run = rig.scan.currentPlan()                         # what the next overview scans
    for axis in overview.axes:
        assert run.regions[axis].length_um == pytest.approx(overview.field_um)
    assert rig.widget.overviewSizeLabel.text() == '20 µm'
    assert 'Field 20' in rig.widget.overviewLabel.text()


def test_the_slider_spans_small_to_the_scanners_reach(rig):
    slider = rig.widget.overviewSizeSlider
    sizes = []
    rig.widget.sigOverviewFieldChanged.connect(sizes.append)
    slider.setValue(slider.maximum())
    slider.setValue(slider.minimum())
    assert sizes == [pytest.approx(100.0), pytest.approx(2.0)]


def test_a_size_beyond_reach_is_kept_to_it_and_explained(rig):
    rig.scan.setOverviewField(500.0)
    _settleOverview(rig)
    state = rig.scan._simple()
    assert state['overviewFieldUm'] == pytest.approx(100.0)
    overview = state['overview']
    assert overview.field_um < 100.0                     # the turnaround needs some
    assert 'beyond what the scanners reach' in overview.note
    assert overview.note in rig.widget.overviewLabel.text()


def test_the_overview_size_is_saved_with_the_panel(qtbot):
    first = Rig()
    try:
        first.scan.setOverviewField(25.0)
        _settleOverview(first)
        saved = first.scan.getComponentState()
    finally:
        first.close()
    assert saved['cloak']['overviewFieldUm'] == pytest.approx(25.0)
    second = Rig()
    try:
        second.scan.applyComponentState(saved, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
        assert second.scan._simple()['overviewFieldUm'] == pytest.approx(25.0)
        assert second.scan._simple()['overview'].field_um == pytest.approx(25.0, abs=0.3)
    finally:
        second.close()


def test_the_first_acquisition_dwells_four_times_the_shortest(rig):
    from imswitch.imcontrol.controller.controllers.ScanControllerSimplePointScan import (
        DEFAULT_DWELL_FACTOR)
    plan = rig.scan._simple()['acquisition']
    limits = rig.scan._scanLimits()
    fast = plan.dims[0]
    shortest = limits.min_dwell_s(fast, plan.regions[fast].step_um)
    expected = min(DEFAULT_DWELL_FACTOR * shortest, limits.max_dwell_s)
    assert plan.dwell_s == pytest.approx(expected, rel=0.05)
    assert plan.dwell_s >= shortest


def test_the_default_acquisition_is_inside_the_overview(rig):
    state = rig.scan._simple()
    plan = state['acquisition']
    assert plan.dims == ('X', 'Y')
    assert plan.channels == (('405 (ON)',),)
    for region in plan.regions.values():
        assert region.length_um < state['overview'].field_um
        assert region.pixels * region.step_um == pytest.approx(region.length_um)


# ---------------------------------------------------------------------------
# Running (D3)
# ---------------------------------------------------------------------------

def test_the_overview_runs_live_until_stop_and_ends_once(rig):
    frames = []
    rig.master.detectorsManager['APD'].sigImageUpdated.connect(
        lambda im, init, scale: frames.append(im))
    rig.widget.startButton.click()
    QtTest.QTest.qWait(2500)
    assert rig.scan.isRunning or rig.scan.__dict__.get('_repeatPending')
    rig.widget.stopButton.click()

    assert rig.waitForEnd()
    assert rig.count('iteration') >= 2
    assert rig.count('sigScanEnded') == 1
    assert frames and all(frame_geometry_of(f) is not None for f in frames)



def test_start_again_shows_a_blank_image_and_live_frames_overwrite_the_last(rig):
    """A second Start over the same field: its first frame holds none of the
    first run's pixels (it showed the whole last image at once and seemed
    done; reported 2026-12-18). Within a Live run each frame is drawn over
    the one before, line by line, as before. Simulated NI-DAQ."""
    apd = rig.master.detectorsManager['APD']
    frames = []
    apd.sigImageUpdated.connect(lambda im, init, scale: frames.append(
        (frame_geometry_of(im), np.array(im, copy=True))))

    rig.scan.setSimpleScanMode('acquisition')
    for run in range(2):
        frames.clear()
        rig.events.clear()
        rig.widget.startButton.click()
        assert rig.waitForEnd()
        assert frames
        if run == 1:
            geometry, first = frames[0]
            assert not np.any(first), 'the new run started on the last image'
            assert geometry.run is not None and geometry.iteration == 0

    rig.scan.setSimpleScanMode('overview')            # Live: frames repeat
    frames.clear()
    rig.events.clear()
    rig.widget.startButton.click()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not any(
            g is not None and g.iteration and g.iteration >= 1 for g, _ in frames):
        QtTest.QTest.qWait(50)
    rig.widget.stopButton.click()
    assert rig.waitForEnd()
    second = [(g, f) for g, f in frames if g is not None and g.iteration == 1]
    assert second, 'no second Live frame'
    runs = {g.run for g, _ in frames if g is not None}
    assert len(runs) == 1                              # one run, its iterations
    assert np.any(second[0][1]), 'a Live frame started blank'


def test_stop_between_live_frames_ends_the_run_as_done(rig, caplog, monkeypatch):
    """The rig logged 'Scan failed' for a Stop that landed in the re-arm gap
    between two Live frames: the abort failed the held run."""
    armRepeat = rig.scan._armRepeatScan
    stoppedInGap = []

    def armThenStop():
        armRepeat()                                # the next frame is pending
        if not stoppedInGap and rig.count('iteration') >= 2:
            stoppedInGap.append(rig.scan._repeatPending)
            rig.widget.stopButton.click()

    monkeypatch.setattr(rig.scan, '_armRepeatScan', armThenStop)
    rig.widget.startButton.click()

    assert rig.waitForEnd()
    assert stoppedInGap == [True]
    assert rig.count('sigScanDone') == 1
    assert rig.count('sigScanEnded') == 1
    assert 'Scan failed' not in caplog.text
    assert not rig.scan._isBusy()


def test_slow_live_frames_are_shown_but_never_shrink_the_overview(rig):
    """A rig's re-arm between frames can take most of a second. The panel
    used to fit it into the frame budget by re-planning the overview, which
    changed the pixels between runs and collapsed every size to the
    smallest overview."""
    overview = rig.scan._simple()['overview']
    for _ in range(3):
        rig.scan._recordFramePeriod()
    rig.scan.framePeriodsMeasured([2.0, 2.0, 2.0])

    assert rig.scan._simple()['overview'] == overview
    assert '0.5' in rig.widget.measuredLabel.text()
    rig.widget.overviewSizeSlider.setValue(rig.widget.overviewSizeSlider.value() - 150)
    QtTest.QTest.qWait(300)                      # the size replan is debounced
    assert rig.scan._simple()['overview'].pixels > overview.pixels * 0.9


def test_a_live_overview_draws_each_frame_over_the_last(rig):
    """Every Live frame lands where the last one did: the APD keeps one
    buffer, so the image is overwritten line by line instead of starting
    blank at every frame."""
    apd = rig.master.detectorsManager['APD']
    storages = []
    rig.master.nidaqManager.sigScanDone.connect(lambda *a: storages.append(apd._image))
    rig.widget.startButton.click()
    deadline = time.monotonic() + 20.0
    while len(storages) < 3 and time.monotonic() < deadline:
        QtTest.QTest.qWait(50)
    rig.widget.stopButton.click()
    assert rig.waitForEnd()

    assert len(storages) >= 3
    assert all(storage is storages[0] for storage in storages)


def test_a_run_shows_its_progress_on_the_simple_page(rig, qtbot):
    """The backend's progress bar, shown on the simple page too -- also with
    the backend's own box for it unticked (an Advanced setting)."""
    rig.panel.backend.setProgressEnabled(False)
    progress = rig.widget.progressRow
    # MoNaLISA may relocate the shared progress widget, but ordinary Simple
    # Point Scan retains ScanCloakView's default placement.
    assert progress.parentWidget() is rig.widget
    assert not progress.isVisibleTo(rig.widget)
    rig.widget.startButton.click()
    qtbot.waitUntil(lambda: progress.isVisibleTo(rig.widget), timeout=5000)
    assert rig.widget.progressLabel.text()
    rig.widget.stopButton.click()
    assert rig.waitForEnd()
    qtbot.waitUntil(lambda: not progress.isVisibleTo(rig.widget), timeout=2000)


def test_an_external_start_runs_exactly_one_iteration_even_in_live_overview(rig):
    """A recording or script owns any series (plan D3): an external start runs
    one iteration whatever the panel says -- even after a Live run left the
    panel's own mode behind, and even if Live is ticked during the run."""
    rig.widget.startButton.click()                 # a Live overview first
    QtTest.QTest.qWait(500)
    rig.widget.stopButton.click()
    assert rig.waitForEnd()
    rig.events.clear()

    rig.scan.runScanExternal(True, False)
    rig.widget.setLive(True)                      # Live ticked mid-run
    ended = rig.waitForEnd(timeoutS=8.0)
    if not ended:                                 # clean up a looping mutant
        rig.widget.stopButton.click()
        rig.waitForEnd()
    assert ended
    QtTest.QTest.qWait(300)
    assert rig.count('iteration') == 1
    assert rig.count('sigScanEnded') == 1


def test_a_recording_counts_the_positions_of_the_scan_it_will_run(rig):
    """A Scan-once recording asks for the position count first, before
    anything has rebuilt the dicts from the simple page; it used to get the
    backend widget's scan and refuse its own layout as a mismatch."""
    rig.scan.getComponentState()   # leaves the acquisition's dicts behind
    assert rig.scan.currentPlan() != rig.scan._simple()['acquisition']
    detector = next(iter(rig.setup.detectors))
    positions = rig.scan.getNumScanPositions()
    layout = rig.scan.getAcquisitionLayouts((detector,))[detector]
    loops = {loop.kind: loop.count for loop in layout.event_loops}

    run = rig.scan.currentPlan()
    assert positions == loops['scan_x'] * loops['scan_y']
    assert positions == int(np.prod([run.regions[d].pixels for d in run.dims]))


def test_modes_cannot_be_switched_while_running(rig):
    rig.widget.startButton.click()
    QtTest.QTest.qWait(300)
    rig.scan.setSimpleScanMode('acquisition')
    assert rig.scan._simple()['mode'] == 'overview'
    assert 'Stop the scan' in rig.widget.messageLabel.text()
    rig.widget.stopButton.click()
    assert rig.waitForEnd()


# ---------------------------------------------------------------------------
# Channel power (D5)
# ---------------------------------------------------------------------------

def test_a_power_setting_that_cannot_be_built_refuses_the_start(rig):
    _edit(rig, channel_power_on=True, channel_power={'405 (ON)': (50.0,)})
    rig.scan.setSimpleScanMode('acquisition')
    rig.widget.startButton.click()
    QtTest.QTest.qWait(300)

    assert rig.rejections and 'no analog channel' in rig.rejections[0]
    assert 'sigScanStarting' not in rig.events
    assert not rig.scan.isRunning
    assert 'Not started' in rig.widget.messageLabel.text()


def test_a_refusal_message_does_not_outlive_the_next_start(rig):
    """The red *Not started: ...* stayed on the panel after the plan was fixed
    and the scan ran, and "Stopped." stayed after the next run began."""
    rig.scan.setSimpleScanMode('acquisition')
    _edit(rig, channel_power_on=True, channel_power={'405 (ON)': (50.0,)})
    rig.widget.startButton.click()
    QtTest.QTest.qWait(300)
    assert 'Not started' in rig.widget.messageLabel.text()

    _edit(rig, channel_power_on=False, channel_power={})
    rig.widget.startButton.click()
    QtTest.QTest.qWait(300)
    assert 'Not started' not in rig.widget.messageLabel.text()
    rig.widget.stopButton.click()
    rig.widget.stopButton.click()
    assert rig.waitForEnd()


def test_a_plan_without_lasers_is_refused_and_survives_the_advanced_page(rig, monkeypatch):
    """Every chip dragged off the lanes: Start is refused with the reason
    (not a failed scan), and the trip to the Advanced page and back asks
    nothing and keeps the empty lanes."""
    _edit(rig, channels=())
    rig.scan.setSimpleScanMode('acquisition')
    rig.widget.startButton.click()
    QtTest.QTest.qWait(300)

    assert rig.rejections and 'at least one laser' in rig.rejections[0]
    assert 'sigScanStarting' not in rig.events
    assert not rig.scan.isRunning

    asked = []
    monkeypatch.setattr(rig.scan._panel, 'confirmDiscardAdvanced',
                        lambda text: asked.append(text) or False)
    assert rig.scan.setScanPage('advanced')
    assert rig.scan.setScanPage('simple')
    assert asked == []
    assert rig.scan.scanPage() == 'simple'
    assert rig.scan._simple()['acquisition'].channels == ()


def test_a_power_waveform_that_is_not_built_refuses_the_start(rig):
    """Advanced swallows a failed power injection and scans without it; this
    panel checks the built waveforms and refuses instead."""
    state = rig.scan._simple()
    limits = state['limits']
    state['limits'] = dataclasses.replace(limits, gates=tuple(
        dataclasses.replace(g, power_capable=True) for g in limits.gates))
    _edit(rig, channel_power_on=True, channel_power={'405 (ON)': (50.0,)})
    rig.scan.setSimpleScanMode('acquisition')
    rig.widget.startButton.click()
    QtTest.QTest.qWait(300)

    assert rig.rejections and 'could not be built' in rig.rejections[0]
    assert 'sigScanStarting' not in rig.events


# ---------------------------------------------------------------------------
# Edits and readouts
# ---------------------------------------------------------------------------

def test_the_dwell_never_goes_below_what_the_scanner_allows(rig):
    regions = {axis: AxisRegion(0.0, 20.0, 5.0) for axis in ('X', 'Y')}
    plan = _edit(rig, regions=regions, dwell_s=1e-6)
    assert plan.dwell_s == pytest.approx(50e-6)      # 5 µm at 0.1 µm/µs


def test_a_region_beyond_the_scanners_range_is_explained(rig):
    rig.scan.setSimpleScanMode('acquisition')
    regions = {axis: AxisRegion(0.0, 140.0, 0.5) for axis in ('X', 'Y')}   # the mock reaches 100 µm
    _edit(rig, regions=regions)
    rig.scan._refreshEstimate()
    assert 'outside' in rig.widget.estimateNote.text()


def test_a_pipeline_plan_sizes_the_lateral_axes_and_keeps_the_z_stack(rig):
    """applyAcquisitionPlan's length and step are for the axes of the image a
    box is drawn on; a Z-stack keeps its own (it became a 50-plane stack at
    the lateral step, its centre moved)."""
    regions = {'X': AxisRegion(0.0, 20.0, 0.5), 'Y': AxisRegion(0.0, 20.0, 0.5),
               'Z': AxisRegion(2.0, 4.0, 1.0)}
    _edit(rig, dims=('X', 'Y', 'Z'), regions=regions)
    rig.scan.applyAcquisitionPlan(centres_um={'X': 5.0, 'Y': -5.0}, length_um=10.0, step_um=0.2)
    plan = rig.scan._simple()['acquisition']
    for axis, centre in (('X', 5.0), ('Y', -5.0)):
        assert plan.regions[axis].center_um == pytest.approx(centre)
        assert plan.regions[axis].length_um == pytest.approx(10.0)
        assert plan.regions[axis].step_um == pytest.approx(0.2)
    z = plan.regions['Z']
    assert (z.center_um, z.length_um, z.step_um) == pytest.approx((2.0, 4.0, 1.0))
    # per axis, Z can be set too; a length beyond the scanners' reach is the reach
    rig.scan.applyAcquisitionPlan(length_um={'Z': 6.0, 'X': 1000.0}, step_um={'Z': 0.5})
    plan = rig.scan._simple()['acquisition']
    assert plan.regions['Z'].length_um == pytest.approx(6.0)
    assert plan.regions['Z'].step_um == pytest.approx(0.5)
    reach = rig.scan._simple()['limits'].axis('X').range_um
    assert plan.regions['X'].length_um <= reach[1] - reach[0] + 1e-9


def test_a_pipeline_step_that_maps_z_sizes_z(rig):
    """A run-scan step whose ``axes`` map Z and X (centres named for both)
    sizes both, as the catalog says; Y, not mapped, keeps its own."""
    regions = {'X': AxisRegion(0.0, 20.0, 0.5), 'Y': AxisRegion(0.0, 20.0, 0.5),
               'Z': AxisRegion(2.0, 4.0, 1.0)}
    _edit(rig, dims=('X', 'Y', 'Z'), regions=regions)
    rig.scan.applyAcquisitionPlan(centres_um={'Z': 3.0, 'X': 1.0}, length_um=2.0, step_um=0.25)
    plan = rig.scan._simple()['acquisition']
    for axis in ('Z', 'X'):
        assert (plan.regions[axis].length_um, plan.regions[axis].step_um) == pytest.approx((2.0, 0.25))
    assert (plan.regions['Y'].length_um, plan.regions['Y'].step_um) == pytest.approx((20.0, 0.5))


def test_a_z_stack_added_on_the_page_is_centred_at_focus(rig):
    """A new axis starts where the positioner stands (focus), not at 0 µm,
    which on a piezo set to focus elsewhere scanned the wrong planes or was
    refused as outside the range."""
    rig.master.positionersManager['Z'].setPosition(3.0, 'Z')
    plan = rig.widget._planWithDims(('X', 'Y', 'Z'))
    assert plan.regions['Z'].center_um == pytest.approx(3.0)
    rig.widget.sigAcquisitionEdited.emit(plan)
    assert rig.scan._simple()['acquisition'].regions['Z'].center_um == pytest.approx(3.0)


def test_unscanned_positioners_stay_where_they_are(rig):
    rig.master.positionersManager['Z'].setPosition(3.0, 'Z')
    analog = rig.scan.currentPlan()
    assert analog.park['Z'] == pytest.approx(3.0)


# ---------------------------------------------------------------------------
# Saved state (D4)
# ---------------------------------------------------------------------------

def test_the_saved_dicts_are_the_acquisition_even_in_overview_mode(rig):
    state = rig.scan.getComponentState()
    acquisition = rig.scan._simple()['acquisition']
    assert state['cloak']['mode'] == 'overview'
    assert state['cloak']['page'] == 'simple'
    lengths = state['analogParameterDict']['axis_length'][:2]
    assert lengths == [acquisition.regions['X'].length_um, acquisition.regions['Y'].length_um]


def test_a_saved_state_restores_the_panel(qtbot):
    first = Rig()
    try:
        _edit(first, channels=(('405 (ON)',), ('561 (EXC)',)), dwell_s=80e-6)
        first.scan.setSimpleScanMode('acquisition')
        saved = first.scan.getComponentState()
    finally:
        first.close()
    second = Rig()
    try:
        warnings = second.scan.applyComponentState(
            saved, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
        restored = second.scan._simple()
        assert warnings == []
        assert restored['mode'] == 'acquisition'
        assert restored['acquisition'].channels == (('405 (ON)',), ('561 (EXC)',))
        assert restored['acquisition'].dwell_s == pytest.approx(80e-6)
    finally:
        second.close()


def test_an_advanced_scan_it_cannot_show_opens_on_the_advanced_page(rig):
    """Plan §10: not refused any more -- restored where it can be shown, with
    the reason, and the last simple plan kept for coming back."""
    before = rig.scan._simple()['acquisition']
    analog, digital = plan_to_dicts(before, rig.scan._scanLimits())
    digital.update(advanced_mode=True,
                   pulse_starts_s={'405 (ON)': [[1e-5]]},
                   pulse_ends_s={'405 (ON)': [[2e-5]]})
    warnings = rig.scan.applyComponentState(
        {'analogParameterDict': analog, 'digitalParameterDict': digital},
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)

    assert len(warnings) == 1
    assert 'timing windows' in warnings[0] and 'Advanced page' in warnings[0]
    assert rig.scan.scanPage() == 'advanced'
    assert rig.panel.page() == 'advanced'
    assert 'timing windows' in rig.panel.noteLabel.text()
    assert rig.scan._simple()['acquisition'] == before
    _, held = rig.scan._readBackendWidget()
    assert held['advanced_mode'] is True
    assert held['pulse_starts_s']['405 (ON)'][0] == pytest.approx([1e-5])


def test_the_same_dicts_build_the_same_waveforms_in_advanced(rig, qtbot):
    """Plan D4, claim 1: a Simple scan loaded into the Advanced panel (its
    widget and serializer) builds identical AO and DO waveforms."""
    # a parked position off Advanced's 1 nm grid
    rig.master.positionersManager['Z'].setPosition(3.00049, 'Z')
    plan = _edit(rig, channels=(('405 (ON)',), ('488 (EXC)', '561 (EXC)')))
    simpleAnalog, simpleDigital = plan_to_dicts(rig.scan._withCurrentPark(plan),
                                                rig.scan._scanLimits())

    positioners = rig.scan.positioners
    ttl = rig.scan.TTLDevices
    advanced = ScanWidgetAdvanced(optionsBasic)
    advanced.initControls(positioners.keys(), ttl.keys(), 'ms')
    serializer = AdvancedScanParameterSerializer()
    serializer.apply(advanced, copy.deepcopy(simpleAnalog), copy.deepcopy(simpleDigital),
                     positioners, ttl)
    advancedAnalog, _ = serializer.build_analog(advanced, positioners)
    advancedDigital = serializer.build_digital(advanced, advancedAnalog, positioners, ttl)

    simpleSignals, _ = ScanControllerAdvanced._make_full_scan(
        rig.scan, simpleAnalog, simpleDigital)
    advancedSignals, _ = ScanControllerAdvanced._make_full_scan(
        rig.scan, advancedAnalog, advancedDigital)
    # parking is part of the scan too: runScanAdvanced moves unscanned axes
    assert advancedAnalog['axis_centerpos'] == simpleAnalog['axis_centerpos']
    for kind in ('scanSignalsDict', 'TTLCycleSignalsDict'):
        assert sorted(simpleSignals[kind]) == sorted(advancedSignals[kind])
        for name in simpleSignals[kind]:
            np.testing.assert_array_equal(simpleSignals[kind][name],
                                          advancedSignals[kind][name], err_msg=name)


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.


# ---------------------------------------------------------------------------
# Save and Timepoints (as on the Simple MoNaLISA page)
# ---------------------------------------------------------------------------

def _recordCalls(rig, monkeypatch, accepted=True):
    calls = []

    class _Result:
        def __init__(self):
            self.accepted, self.reason = accepted, '' if accepted else 'busy'

    def record(source, detectors, *, use_series=True):
        calls.append((source, tuple(detectors), use_series))
        return _Result()
    monkeypatch.setattr(rig.channel.recordingWorkflow, 'record_scan_series', record)
    return calls


def test_save_in_acquisition_records_through_recording_and_runs_no_scan_of_its_own(
        rig, monkeypatch):
    calls = _recordCalls(rig, monkeypatch)
    rig.scan.setSimpleScanMode('acquisition')
    rig.widget.saveAcquireCheck.setChecked(True)
    assert rig.channel.recordingWorkflow.recording_acquisition_owner() is rig.scan
    assert not rig.widget.liveBox.isEnabled()

    rig.widget.startButton.click()
    QtTest.QTest.qWait(200)
    assert calls == [(rig.scan, tuple(rig.scan._pointDetectorNames()), False)]
    assert rig.count('sigScanStarting') == 0      # Recording starts it, not Start

    rig.widget.seriesEnabledCheck.setChecked(True)
    assert rig.widget.seriesTimepointsSpin.value() == 2
    assert rig.channel.recordingWorkflow.get_scan_series_settings().timepoints == 2
    rig.widget.startButton.click()
    assert calls[-1][2] is True


def test_save_is_not_offered_in_overview_and_gives_back_recording(rig, monkeypatch):
    calls = _recordCalls(rig, monkeypatch)
    rig.scan.setSimpleScanMode('acquisition')
    rig.widget.saveAcquireCheck.setChecked(True)
    rig.scan.setSimpleScanMode('overview')
    assert not rig.widget.saveAcquireCheck.isEnabled()
    assert 'switch to Acquisition' in rig.widget.saveAcquireCheck.toolTip()
    assert rig.channel.recordingWorkflow.recording_acquisition_owner() is None

    rig.widget.startButton.click()                # the live overview, unsaved
    QtTest.QTest.qWait(300)
    rig.widget.stopButton.click()
    assert rig.waitForEnd()
    assert calls == []


def test_save_is_refused_while_another_panel_holds_recording(rig):
    other = object()
    assert rig.channel.recordingWorkflow.set_recording_acquisition_owner(other, True)
    rig.scan.setSimpleScanMode('acquisition')
    rig.widget.saveAcquireCheck.setChecked(True)
    assert not rig.widget.saveAcquireCheck.isChecked()
    assert 'another scan widget' in rig.widget.messageLabel.text()


def test_stop_between_two_timepoints_ends_this_panels_timelapse(rig, monkeypatch):
    stopped = []
    workflow = rig.channel.recordingWorkflow
    monkeypatch.setattr(workflow, 'stop_scan_series',
                        lambda source: stopped.append(source) or True)
    rig.scan.setSimpleScanMode('acquisition')
    workflow.publish_scan_series_activity(rig.scan, True)
    assert not rig.widget.saveAcquireCheck.isEnabled()      # settings frozen
    assert not rig.widget.startButton.isEnabled()
    rig.widget.setRunning(True)                             # one timepoint's scan
    rig.widget.setRunning(False)                            # ... ends; the next waits
    assert not rig.widget.startButton.isEnabled() and rig.widget.stopButton.isEnabled()
    rig.scan.runScan()                                      # e.g. from a menu
    QtTest.QTest.qWait(200)
    assert rig.count('sigScanStarting') == 0
    assert 'press Stop' in rig.widget.messageLabel.text()
    rig.widget.stopButton.click()
    assert stopped == [rig.scan]
    workflow.publish_scan_series_activity(rig.scan, False)
    assert rig.widget.saveAcquireCheck.isEnabled()
    assert rig.widget.startButton.isEnabled()


def test_an_applied_positioner_scale_changes_the_reach(rig):
    """The Simple page's reach in µm comes from volts x conversionFactor; a
    calibration's Apply changes the factor in the setup and tells the panel."""
    name = rig.scan._simple()['limits'].overview_axes[0]
    before = rig.scan._simple()['limits'].axis(name).range_um
    props = rig.setup.positioners[name].managerProperties
    key = 'conversionFactor' if 'conversionFactor' in props else None
    assert key is not None
    props[key] = float(props[key]) * 2.0
    rig.scan.positionerScaleChanged(name)
    after = rig.scan._simple()['limits'].axis(name).range_um
    assert after[1] - after[0] == pytest.approx(2.0 * (before[1] - before[0]))
    assert rig.scan.__dict__.get('_designCache') is None
