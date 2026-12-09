"""The dev panels in the common Stop (docs/gui.rst, "Stop").

Timelapse, smart pipeline, event-triggered acquisition take part the way the
scan, Recording and Tiling panels do: registered while running, the first
Stop is graceful (the unit in flight finishes), a second is now, and nothing
of theirs starts while a stop is pending. Simulated: the panels' own test
harnesses with a real StopCoordinator.
"""
from types import SimpleNamespace

from imswitch.imcontrol.controller._common_stop import CommonStopMember
from imswitch.imcommon.model.smartpipeline import Frame
from imswitch.imcontrol.model.smartpipeline.mock import MockActions
from imswitch.imcontrol.model.stop_coordinator import GRACEFUL, IDLE, NOW, StopCoordinator

from . import test_smartpipeline_engine as _engine
from .test_event_triggered_smart_modes import _make_controller
from .test_timelapse_controller import _Harness


def _blocker(coordinator, name='Scan'):
    blocker = coordinator.register(name, unit='frame', requestGraceful=lambda: True,
                                   requestNow=lambda: True)
    coordinator.request_stop()
    return blocker


# ---------------------------------------------------------------------------
# Timelapse: unit = timepoint, outer to what it drives
# ---------------------------------------------------------------------------

def _timelapse(qtbot, tmp_path, monkeypatch):
    h = _Harness(qtbot, tmp_path, monkeypatch)
    coordinator = StopCoordinator()
    h.ctrl._commChannel.stopCoordinator = coordinator
    return h, coordinator


def test_timelapse_first_stop_lets_the_timepoint_finish(qtbot, tmp_path, monkeypatch):
    h, coordinator = _timelapse(qtbot, tmp_path, monkeypatch)
    h.configureCamera()
    h.ctrl.startTimelapse()
    (participant,) = coordinator.participants()
    assert participant.name == 'Timelapse' and participant.drives
    recording = coordinator.register('Recording', unit='timepoint', parent=None,
                                     requestGraceful=lambda: True, requestNow=lambda: True)
    h.releasePoint(0)
    h.widget.stopButton.click()                          # the panel's Stop
    assert coordinator.stage == GRACEFUL
    assert h.recording.stops == [h.ctrl]                 # its own stop, after the point
    assert h.laser.active['L488'] is True, 'the point is still being recorded'
    h.ctrl._commonStop.onStateChanged()
    assert h.widget.stopButton.text() == (
        'Stopping after this timepoint… (click again to stop now)')
    assert h.widget.stopButton.isEnabled()
    h.recording.terminal()
    h.recording.onEnded(False, '')
    recording.end()
    assert h.ctrl._run is None and coordinator.stage == IDLE
    assert h.widget.stopButton.text() == 'Stop'
    assert not any(h.laser.active.values())


def test_timelapse_is_not_started_during_a_pending_stop(qtbot, tmp_path, monkeypatch):
    h, coordinator = _timelapse(qtbot, tmp_path, monkeypatch)
    blocker = _blocker(coordinator)
    h.configureCamera()
    h.ctrl.startTimelapse()
    assert h.ctrl._run is None and h.recording.calls == []
    assert 'stopping Scan after this frame' in h.widget.statusLabel.text()
    blocker.end()


# ---------------------------------------------------------------------------
# Smart pipeline: unit = the action in flight
# ---------------------------------------------------------------------------

def _armedEngine():
    actions = MockActions(auto_complete=False)
    eng = _engine.engine(mode='experiment', actions=actions, wait_actions=False)
    eng.arm()
    first = eng.tick(Frame(_engine.FRAMES[0], 'Camera', 0, 0.0))
    assert first.started == 'mv' and eng.busy
    return eng, actions


def test_smart_pipeline_stops_after_the_action_in_flight():
    eng, actions = _armedEngine()
    stopped = []
    assert eng.stop_after_chain(lambda: stopped.append(1)) is False
    again = eng.tick(Frame(_engine.FRAMES[2], 'Camera', 1, 1.0))
    assert again.started is None and eng.log.events('dropped-stopping')   # nothing new
    actions.settle_all()                                 # the move completes ...
    assert stopped == [1]                                # ... and the run is stopped then
    assert [r.action for r in actions.requests] == ['move-to']   # the chained snap never starts
    assert eng.summary.actions_completed == 1


def test_smart_pipeline_stops_at_once_when_nothing_is_in_flight():
    eng = _engine.engine(mode='experiment', actions=MockActions(), wait_actions=False)
    eng.arm()
    stopped = []
    assert eng.stop_after_chain(lambda: stopped.append(1)) is True and stopped == [1]


# ---------------------------------------------------------------------------
# Event-triggered (EtSTED): its stop never aborts the triggered scan
# ---------------------------------------------------------------------------

def _eventTriggered():
    controller = _make_controller(enabled=False)
    coordinator = StopCoordinator()
    controller._commChannel = SimpleNamespace(stopCoordinator=coordinator)
    controller._commonStop = CommonStopMember(
        controller, 'etSTED', requestNow=controller._stopForCommonStop,
        alive=controller._commonStopAlive)
    return controller, coordinator


def test_event_triggered_stop_is_the_common_stop():
    controller, coordinator = _eventTriggered()
    controller.initiate()
    assert controller._experimentActive
    (participant,) = coordinator.participants()
    assert participant.name == 'etSTED' and not participant.supportsGraceful
    controller.initiate()                                # its Stop button
    assert not controller._experimentActive
    assert coordinator.stage == IDLE and not coordinator.participants()


def test_event_triggered_start_is_refused_during_a_pending_stop():
    controller, coordinator = _eventTriggered()
    blocker = _blocker(coordinator, 'Timelapse')
    controller.initiate()
    assert not controller.__dict__.get('_experimentActive', False)
    assert coordinator.stage in (GRACEFUL, NOW)
    blocker.end()
