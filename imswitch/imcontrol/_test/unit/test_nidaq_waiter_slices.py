"""The task waiter leaves its task free between short waits.

NI-DAQmx lets one thread at a time into a task. A waiter parked in one
infinite ``wait_until_done`` therefore kept Stop's calls on that task out
until the scan had played to its end.
"""
import importlib

import pytest

from imswitch.imcontrol.model.managers.NidaqManager import WaitThread

module = importlib.import_module('imswitch.imcontrol.model.managers.NidaqManager')


class _Timeout(Exception):
    error_code = -200560


class _Task:
    def __init__(self, timeouts=0, failure=None):
        self.timeouts, self.failure, self.waits = timeouts, failure, []

    def wait_until_done(self, timeout=None):
        self.waits.append(timeout)
        if self.failure is not None:
            raise self.failure
        if len(self.waits) <= self.timeouts:
            raise _Timeout()


@pytest.fixture
def waiter(monkeypatch):
    monkeypatch.setattr(module, '_WAITER_GAP_S', 0.0)
    waiter = WaitThread()
    done = []
    waiter.sigWaitDone.connect(lambda: done.append(True))
    waiter.done = done
    return waiter


def test_the_wait_is_never_infinite(waiter):
    task = _Task()
    waiter.connect(task)
    waiter.run()
    assert task.waits == [module._WAITER_SLICE_S]
    assert waiter.failure is None and waiter.done == [True]


def test_a_task_still_running_is_waited_for_again(waiter):
    task = _Task(timeouts=3)
    waiter.connect(task)
    waiter.run()
    assert len(task.waits) == 4
    assert waiter.failure is None and not waiter.running


def test_a_waiter_told_to_stop_does_not_go_back_in(waiter):
    task = _Task(timeouts=10**9)
    waiter.connect(task)
    original = task.wait_until_done

    def wait(timeout=None):
        if len(task.waits) == 2:
            waiter.running = False
        original(timeout)
    task.wait_until_done = wait
    waiter.run()
    assert len(task.waits) == 3
    assert waiter.failure is None and waiter.done == [True]


def test_a_driver_error_is_kept_as_the_failure(waiter):
    error = RuntimeError('device removed')
    task = _Task(failure=error)
    waiter.connect(task)
    waiter.run()
    assert waiter.failure is error and waiter.done == [True]
