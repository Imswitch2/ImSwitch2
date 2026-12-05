"""The common Stop's model (imswitch/imcontrol/model/stop_coordinator.py).

Pure: no Qt, no devices. Participants are recorded callbacks standing in for
the activities -- a scan, a timelapse, tiling -- that register while running.
"""
import logging
import threading

import pytest

from imswitch.imcontrol.model.stop_coordinator import (
    AUTO, GRACEFUL, IDLE, NOW, StopCoordinator, request_common_stop,
    start_refusal, stop_coordinator_of,
)


class Activity:
    """A registered activity that records what it was asked."""

    def __init__(self, coordinator, name, unit='frame', *, graceful=True,
                 parent=None, drives=False, log=None, gracefulResult=True,
                 nowResult=True):
        self.calls = log if log is not None else []
        self.name = name
        self.gracefulResult = gracefulResult
        self.nowResult = nowResult
        self.participant = coordinator.register(
            name, unit=unit,
            requestGraceful=self.graceful if graceful else None,
            requestNow=self.now, parent=parent, drives=drives)

    def graceful(self):
        self.calls.append((self.name, GRACEFUL))
        result = self.gracefulResult
        if isinstance(result, Exception):
            raise result
        return result

    def now(self):
        self.calls.append((self.name, NOW))
        result = self.nowResult
        if isinstance(result, Exception):
            raise result
        return result

    def end(self):
        self.participant.end()


@pytest.fixture
def coordinator():
    return StopCoordinator(logger=logging.getLogger('test_stop_coordinator'))


def test_nothing_running_is_idle_and_asks_nobody(coordinator):
    assert coordinator.request_stop() == IDLE
    assert coordinator.request_stop(now=True) == IDLE
    assert coordinator.stage == IDLE and coordinator.refusal() == ''


def test_first_request_is_graceful_a_second_is_now(coordinator):
    scan = Activity(coordinator, 'Scan', 'frame')
    assert coordinator.request_stop() == GRACEFUL
    assert scan.calls == [('Scan', GRACEFUL)]
    state = coordinator.state()
    assert state.stage == GRACEFUL and state.message == 'Stopping Scan after this frame'
    assert state.buttonText() == 'Stopping after this frame… (click again to stop now)'
    assert scan.participant.stopping

    assert coordinator.request_stop() == NOW
    assert scan.calls == [('Scan', GRACEFUL), ('Scan', NOW)]
    assert coordinator.state().buttonText() == 'Stopping…'
    assert coordinator.request_stop() == NOW            # a third: nothing more to ask
    assert scan.calls == [('Scan', GRACEFUL), ('Scan', NOW)]

    scan.end()                                           # the stop is done
    assert coordinator.stage == IDLE and not coordinator.participants()


def test_now_goes_straight_to_the_immediate_stop(coordinator):
    scan = Activity(coordinator, 'Scan')
    assert coordinator.request_stop(now=True) == NOW
    assert scan.calls == [('Scan', NOW)]


def test_an_activity_without_a_unit_is_stopped_now_on_the_first_request(coordinator):
    rec = Activity(coordinator, 'Recording', unit=None)
    assert coordinator.request_stop() == NOW
    assert rec.calls == [('Recording', NOW)]


def test_graceful_and_now_mix_when_only_some_have_a_unit(coordinator):
    log = []
    lapse = Activity(coordinator, 'Recording', 'timepoint', log=log)
    free = Activity(coordinator, 'Camera recording', unit=None, log=log)
    assert coordinator.request_stop() == GRACEFUL
    assert log == [('Recording', GRACEFUL), ('Camera recording', NOW)]
    assert coordinator.request_stop() == NOW
    assert log[2:] == [('Recording', NOW)]              # the other was already stopped now
    free.end()
    assert coordinator.stage == NOW
    lapse.end()
    assert coordinator.stage == IDLE


def test_it_resets_when_the_activity_ends_by_itself_during_a_graceful_stop(coordinator):
    scan = Activity(coordinator, 'Scan')
    coordinator.request_stop()
    scan.end()                                           # its frame completed: done
    assert coordinator.stage == IDLE
    assert coordinator.request_stop() == IDLE            # nothing left to stop
    assert scan.calls == [('Scan', GRACEFUL)]


def test_an_activity_ending_without_a_stop_leaves_it_idle(coordinator):
    scan = Activity(coordinator, 'Scan')
    scan.end()
    scan.end()                                           # idempotent
    assert coordinator.stage == IDLE and coordinator.participants() == ()


def test_nested_activities_are_asked_outer_first_and_named_by_the_outer_unit(coordinator):
    log = []
    tiling = Activity(coordinator, 'Tiling', 'tile', drives=True, log=log)
    recording = Activity(coordinator, 'Recording', 'timepoint', parent=AUTO,
                         drives=True, log=log)
    scan = Activity(coordinator, 'Scan', 'frame', parent=AUTO, log=log)
    assert recording.participant.parent is tiling.participant
    assert scan.participant.parent is recording.participant     # the latest driver
    assert coordinator.request_stop() == GRACEFUL
    assert log == [('Tiling', GRACEFUL), ('Recording', GRACEFUL), ('Scan', GRACEFUL)]
    assert coordinator.state().message == 'Stopping Tiling after this tile'

    scan.end()                                           # the inner unit finishes ...
    assert coordinator.stage == GRACEFUL                 # ... the outer ones wind down
    assert coordinator.state().message == 'Stopping Tiling after this tile'
    recording.end()
    tiling.end()
    assert coordinator.stage == IDLE


def test_auto_without_a_driver_is_a_root(coordinator):
    scan = Activity(coordinator, 'Scan', parent=AUTO)
    assert scan.participant.parent is None


def test_two_independent_activities_are_both_named(coordinator):
    Activity(coordinator, 'Scan', 'frame')
    Activity(coordinator, 'Recording', 'timepoint')
    coordinator.request_stop()
    assert coordinator.state().message == (
        'Stopping Scan after this frame; Recording after this timepoint')


@pytest.mark.parametrize('failure', [False, RuntimeError('timer already gone')])
def test_a_failed_graceful_stop_escalates_to_now_and_is_logged(coordinator, caplog, failure):
    scan = Activity(coordinator, 'Scan', gracefulResult=failure)
    with caplog.at_level(logging.ERROR):
        assert coordinator.request_stop() == NOW
    assert scan.calls == [('Scan', GRACEFUL), ('Scan', NOW)]
    assert 'graceful stop of Scan failed' in caplog.text


def test_a_failed_immediate_stop_says_so_and_is_retried_on_the_next_request(coordinator, caplog):
    scan = Activity(coordinator, 'Scan', nowResult=RuntimeError('the driver said no'))
    with caplog.at_level(logging.ERROR):
        assert coordinator.request_stop(now=True) == NOW
    state = coordinator.state()
    assert state.failed and 'the driver said no' in state.message
    assert state.buttonText() == 'Stop failed' and scan.participant.nowFailed
    scan.nowResult = True                                # the user clicks again
    assert coordinator.request_stop() == NOW
    assert scan.calls == [('Scan', NOW), ('Scan', NOW)]
    assert not coordinator.state().failed


def test_an_asynchronous_failure_is_reported_by_the_participant(coordinator):
    scan = Activity(coordinator, 'Scan')
    coordinator.request_stop()
    scan.participant.reportFailure(GRACEFUL, 'queued stop raised')
    assert coordinator.stage == NOW and scan.calls[-1] == ('Scan', NOW)
    scan.participant.reportFailure(NOW, 'still busy')
    assert coordinator.state().failed


def test_nothing_starts_while_a_stop_is_pending(coordinator):
    lapse = Activity(coordinator, 'Recording', 'timepoint')
    coordinator.request_stop()
    refusal = coordinator.refusal('The scan')
    assert refusal == ('The scan was not started: stopping Recording after this '
                       'timepoint is in progress.')
    lapse.end()
    assert coordinator.refusal('The scan') == ''


def test_a_stale_participant_never_holds_a_stop_pending(coordinator):
    alive = [True]
    participant = coordinator.register('Scan', unit='frame', requestGraceful=lambda: True,
                                       requestNow=lambda: True, alive=lambda: alive[0])
    coordinator.request_stop()
    assert coordinator.stage == GRACEFUL
    alive[0] = False                                     # its end path forgot end()
    assert coordinator.stage == IDLE and participant.ended
    assert coordinator.refusal() == ''


def test_listeners_hear_every_change(coordinator):
    heard = []
    coordinator.addListener(lambda: heard.append(coordinator.stage))
    scan = Activity(coordinator, 'Scan')
    coordinator.request_stop()
    scan.end()
    assert heard[0] == IDLE and GRACEFUL in heard and heard[-1] == IDLE


def test_requests_from_worker_threads_ask_each_activity_once_per_stage(coordinator):
    """Ten threads press Stop at once: each activity hears graceful once and
    now once, whatever the interleaving."""
    lock = threading.Lock()
    counts = {}

    def recorder(name, kind):
        def call():
            with lock:
                counts[(name, kind)] = counts.get((name, kind), 0) + 1
            return True
        return call

    for name in ('Recording', 'Scan', 'Tiling'):
        coordinator.register(name, unit='frame', requestGraceful=recorder(name, GRACEFUL),
                             requestNow=recorder(name, NOW))
    start = threading.Barrier(10)
    stages = []

    def press():
        start.wait()
        stages.append(coordinator.request_stop())
    threads = [threading.Thread(target=press) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert all(not thread.is_alive() for thread in threads)
    assert counts == {(name, kind): 1 for name in ('Recording', 'Scan', 'Tiling')
                      for kind in (GRACEFUL, NOW)}
    assert stages.count(GRACEFUL) == 1 and stages.count(NOW) == 9
    for participant in coordinator.participants():
        participant.end()
    assert coordinator.stage == IDLE


def test_the_panel_helpers_fall_back_without_a_coordinator(coordinator):
    class Channel:
        pass
    channel = Channel()
    fallback = []
    assert stop_coordinator_of(channel) is None
    assert request_common_stop(channel, fallback=lambda: fallback.append(1)) == IDLE
    assert fallback == [1] and start_refusal(channel) == ''

    channel.stopCoordinator = coordinator
    assert request_common_stop(channel, fallback=lambda: fallback.append(2)) == IDLE
    assert fallback == [1, 2]                            # nothing registered: its own stop
    scan = Activity(coordinator, 'Scan')
    assert request_common_stop(channel, fallback=lambda: fallback.append(3)) == GRACEFUL
    assert fallback == [1, 2] and scan.calls == [('Scan', GRACEFUL)]
    assert start_refusal(channel, 'Tiling').startswith('Tiling was not started')
    scan.end()
