"""The end of a run survives a native stop that takes seconds.

On the rig (repeating PMT point scans, 2026-12-08), now and then at the
natural end of a run one native call took 3.5 to 6.5 s: the stop of the PMT's
input task, the wait of an output task that had finished, or the start of the
thread that was to stop a task. The GUI thread waited for it -- for the thread
to start, then up to 2 s for the stop -- and past those 2 s the run was
failed, its outputs were not put to rest, and the PMT was quarantined and left
out of the 75 scans that followed, until a restart.

Now a task's stop and close at the end of a run run on that task's long-lived
teardown worker (no thread is started), nobody waits for them on the GUI
thread, the run completes when they have ended, and only a stop that never
returns fails the run -- after a long bound, with the lines already at rest,
its task set aside so the rest of the DAQ works, and the detector back by
itself once the driver lets go of it.
"""
import importlib
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from qtpy import QtCore

from imswitch.imcontrol.model.managers.NidaqManager import NidaqManagerError
from imswitch.imcontrol.model.managers.detectors.PMTManager import ScanWorker as PMTScanWorker

from . import test_nidaq_stop_driver_rules as rules
from ._fake_daqmx import Driver, stallThreadStarts

nidaq_module = importlib.import_module('imswitch.imcontrol.model.managers.NidaqManager')

SCAN_S = 0.4
NATIVE_STALL_S = 5.0     # the rig: 3.5 to 6.5 s
GUI_GAP_S = 0.5          # the longest the GUI thread may go without an event


class _ToGui(QtCore.QObject):
    sigRun = QtCore.Signal(object)

    def __init__(self):
        super().__init__()
        self.sigRun.connect(self._run)

    def _run(self, fn):
        fn()


class _Rig(rules._Rig):
    """The real NidaqManager on driver-like tasks, with a PMT that reads
    exactly its run's samples on its own thread and then, on the GUI thread,
    closes its task through the PMT worker's own close() -- the path the rig
    stalled on (PMTManager.stopAcquisitionLocal -> _teardownScan -> close)."""

    def __init__(self, driver):
        super().__init__(driver)
        self.toGui = _ToGui()
        self.closes = []           # (seconds the close took on the GUI thread, error)
        self.armErrors = []
        self.detectorRuns = 0
        self.stuck, self.resolved = [], []
        if hasattr(self.manager, 'sigTaskTeardownStuck'):   # (to run on older code too)
            self.manager.sigTaskTeardownStuck.connect(
                lambda name, message: self.stuck.append((name, message)))
            self.manager.sigTaskTeardownResolved.connect(self.resolved.append)
        self.beats = []
        self.heart = QtCore.QTimer()
        self.heart.setInterval(20)
        self.heart.timeout.connect(lambda: self.beats.append(time.monotonic()))

    def _armDetector(self, *_args):
        try:
            self.detector['generation'] = self.manager.startInputTask(
                'PMT', 'ci', 'Dev1/ctr1', 'finite', '/Dev1/Ctr0InternalOutput', 1e6,
                rules.SAMPLES * rules.TIMER_RATIO, True, 'ao/StartTrigger', 'PFI0')
        except NidaqManagerError as error:
            self.detector['generation'] = None
            self.armErrors.append(str(error))

    def _startDetector(self):
        if self.detector.get('generation') is None:
            return
        super()._startDetector()

    def _readDetector(self):
        generation = self.detector['generation']
        self.detectorRuns += 1
        for _ in range(rules.SAMPLES * rules.TIMER_RATIO // rules.READ):
            self.manager.readInputTask('PMT', rules.READ, generation=generation)
        worker = SimpleNamespace(
            _manager=SimpleNamespace(_simulation_mode=False, _nidaqManager=self.manager),
            _inputTaskClosed=False, _name='PMT', _inputTaskGeneration=generation)
        self.toGui.sigRun.emit(lambda: self._closeOnGui(worker))

    def _closeOnGui(self, worker):
        started, error = time.monotonic(), None
        try:
            PMTScanWorker.close(worker)
            self.manager.completeScanIfIdle()      # as PMTManager._teardownScan does
        except Exception as caught:
            error = caught
        self.closes.append((time.monotonic() - started, error))

    def runAndListen(self):
        self.ends.clear()
        self.run()
        self.beats.clear()
        self.heart.start()
        return time.monotonic()

    def longestGuiGap(self):
        beats = self.beats
        return max((b - a for a, b in zip(beats, beats[1:])), default=float('inf'))

    def close(self):
        self.heart.stop()
        self.driver.releaseStalls()
        super().close()


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(rules, 'SCAN_S', SCAN_S)
    monkeypatch.setattr(nidaq_module, 'READ_TIMEOUT_FLOOR_S', 3.0)
    rig = _Rig(Driver())
    yield rig
    rig.close()


@pytest.mark.parametrize('task', ['PMT', 'TimerTask'],
                         ids=['the-detector-task', 'the-detector-clock'])
def test_a_stop_that_takes_seconds_neither_blocks_the_gui_nor_fails_the_run(
        qtbot, rig, task):
    rig.driver.stall(task, 'stop', NATIVE_STALL_S)
    started = rig.runAndListen()
    qtbot.waitUntil(lambda: bool(rig.ends), timeout=int((NATIVE_STALL_S + 4) * 1000))
    ended = time.monotonic() - started
    assert rig.ends == ['done']                                # not failed
    assert ended > NATIVE_STALL_S - 1.0                        # done once it closed
    assert rig.closes and rig.closes[0][1] is None             # the PMT's teardown did not fail
    assert rig.closes[0][0] < 0.2                              # nor wait for the stop
    assert rig.longestGuiGap() < GUI_GAP_S
    assert not rig.manager.busy and not rig.manager.tasks

    rig.runAndListen()                                         # the next run has the PMT
    qtbot.waitUntil(lambda: bool(rig.ends), timeout=5000)
    assert rig.ends == ['done'] and rig.armErrors == [] and rig.detectorRuns == 2


def test_the_end_of_a_run_starts_no_thread(qtbot, rig, monkeypatch):
    rig.runAndListen()
    held = stallThreadStarts(monkeypatch, NATIVE_STALL_S, 'NidaqTaskTeardown')
    qtbot.waitUntil(lambda: bool(rig.ends), timeout=int((NATIVE_STALL_S + 4) * 1000))
    assert rig.ends == ['done']
    assert held == []
    assert rig.longestGuiGap() < GUI_GAP_S


def test_a_stop_that_never_returns_fails_the_run_late_with_the_lines_already_at_rest(
        qtbot, rig, monkeypatch):
    monkeypatch.setattr(nidaq_module, '_TEARDOWN_SLOW_S', 0.3, raising=False)
    monkeypatch.setattr(nidaq_module, '_TEARDOWN_GIVE_UP_S', 2.0, raising=False)
    rig.driver.stall('PMT', 'stop', None)                     # until released
    rig.runAndListen()
    # At the slow mark the rest worker writes the digital lines, then the
    # lasers' analog power, in that order: wait for both writes.
    def atRest():
        analog = rig.made.get('stopAnalogTask')
        return rig.linesAtRest() and analog is not None and bool(analog.writes)
    qtbot.waitUntil(atRest, timeout=2000)
    assert rig.ends == []                                      # the run still waits
    assert np.all(rig.made['stopAnalogTask'].writes[-1][1] == 0.0)   # STED power off
    qtbot.waitUntil(lambda: bool(rig.ends), timeout=4000)
    assert rig.ends == ['failed']
    assert [name for name, _ in rig.stuck] == ['PMT']
    assert 'did not stop' in rig.stuck[0][1]
    assert rig.longestGuiGap() < GUI_GAP_S
    assert not rig.manager.busy                                # the rest of the DAQ works
    assert 'stuck in the driver: PMT' in rig.manager.describeBusy()

    rig.runAndListen()                                         # no new PMT task meanwhile
    qtbot.waitUntil(lambda: bool(rig.ends), timeout=5000)
    assert rig.armErrors and 'still stuck in the driver' in rig.armErrors[0]

    rig.driver.releaseStalls()                                 # the driver lets go
    qtbot.waitUntil(lambda: rig.resolved == ['PMT'], timeout=3000)
    rig.armErrors.clear()
    rig.runAndListen()
    qtbot.waitUntil(lambda: bool(rig.ends), timeout=5000)
    assert rig.ends == ['done'] and rig.armErrors == []
    assert rig.made['PMT'].closed


def test_each_task_name_keeps_one_teardown_worker_for_the_session(qtbot, rig):
    workers = None
    for _ in range(3):
        rig.runAndListen()
        qtbot.waitUntil(lambda: bool(rig.ends), timeout=5000)
        assert rig.ends == ['done']
        current = dict(rig.manager._teardownWorkers)
        if workers is not None:
            assert all(current[name] is worker for name, worker in workers.items())
        workers = current
    assert {'ao', 'do', 'timer', 'PMT'} <= set(workers)
    assert all(worker.isAlive() for worker in workers.values())
