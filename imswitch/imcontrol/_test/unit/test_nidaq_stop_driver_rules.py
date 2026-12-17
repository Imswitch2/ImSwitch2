"""Stop against tasks that keep NI-DAQmx's threading rules (_fake_daqmx).

On the rig, Stop first did nothing until the scan had played to its end (the
task waiter sat in one infinite wait, and the stop's first call on that task
queued behind it). With the waiter waiting in slices the image stopped at once,
but the laser line stayed on and the panel stayed blocked: the timer -- the
detectors' sample clock -- was stopped first, a detector's read in flight then
waited for samples that no longer came, its task could not be stopped before
the read timed out, and the stop wrote no rest level because not every task had
closed. A stop now puts the lines to rest as soon as the output tasks are
closed, tears the timer down last, and never calls on a closed task.
"""
import importlib
import json
import threading
import time

import numpy as np
import pytest

from imswitch.imcontrol.model import SetupInfo
from imswitch.imcontrol.model.managers.NidaqManager import NidaqManager

from ._fake_daqmx import INVALID_TASK, Driver, FakeDaqError, FakeTask

nidaq_module = importlib.import_module('imswitch.imcontrol.model.managers.NidaqManager')

SCAN_S = 20.0
SAMPLES = 1000
TIMER_RATIO = 10
READ = 50          # one live-update read of the detector, in timer samples


def _setup():
    def laser(digital, analog=None):
        return {'managerName': 'NidaqLaserManager', 'digitalLine': digital,
                'analogChannel': analog, 'valueRangeMin': 0, 'valueRangeMax': 5,
                'managerProperties': {}}
    return SetupInfo.from_json(json.dumps({
        'positioners': {'GalvoX': {
            'managerName': 'NidaqPositionerManager', 'analogChannel': 'Dev1/ao0',
            'digitalLine': None, 'axes': ['X'], 'forScanning': True, 'forPositioning': True,
            'managerProperties': {'conversionFactor': 17.44, 'maxVelocityUmPerUs': 0.1,
                                  'maxAccelerationUmPerUs2': 1e-4}}},
        'lasers': {'L488': laser('Dev1/port0/line0'),
                   'STED': laser('Dev1/port0/line1', 'Dev1/ao2')},
        'detectors': {},
        'scan': {'scanWidgetType': 'Advanced', 'scanDesigner': 'GalvoScanDesigner',
                 'scanDesignerParams': {}, 'TTLCycleDesigner': 'AdvancedScanTTLCycleDesigner',
                 'TTLCycleDesignerParams': {}, 'sampleRate': 100000},
        'nidaq': {'simulation': True, 'timerCounterChannel': 'Dev1/ctr0',
                  'startTrigger': False},
    }), infer_missing=True)


class _Rig:
    """The real NidaqManager on driver-like tasks, with one point detector
    that reads its counter input in live-update chunks on its own thread and
    closes its task when the read ends, as APDManager's worker does."""

    def __init__(self, driver):
        self.driver, self.made, self.ends = driver, {}, []
        self.detector = {}
        manager = self.manager = NidaqManager(_setup())
        manager._NidaqManager__simulating = False
        manager._NidaqManager__backendAvailable = True
        manager._NidaqManager__createChanAOTask = self._ao
        manager._NidaqManager__createLineDOTask = self._do
        manager._NidaqManager__createChanCOTask = self._timer
        manager._NidaqManager__createChanCITask = self._counterInput
        manager._verifyTimerClock = lambda task, rate: {
            'rate_hz': rate, 'timebase_hz': 1e8, 'initial_delay_s': 0.0}
        manager._verifyTaskClock = lambda *args, **kwargs: None
        manager.sigScanStopped.connect(lambda: self.ends.append('stopped'))
        manager.sigScanDone.connect(lambda: self.ends.append('done'))
        manager.sigScanBuildFailed.connect(lambda: self.ends.append('failed'))
        manager.sigScanBuilt.connect(self._armDetector)
        manager.sigScanStarted.connect(self._startDetector)

    def _task(self, name, total, duration, clock=None):
        task = FakeTask(self.driver, name, total=total, duration=duration, clock=clock)
        self.made[name] = task
        return task

    def _ao(self, name, *args, **kwargs):
        return self._task(name, SAMPLES, SCAN_S) if name == 'ScanAOTask' else \
            self._task(name, 10, 0.0)

    def _do(self, name, *args, **kwargs):
        return self._task(name, SAMPLES, SCAN_S) if name == 'ScanDOTask' else \
            self._task(name, 100, 0.0)

    def _timer(self, name, channel, rate, sampsInScan=1000, **kwargs):
        return self._task(name, sampsInScan, SCAN_S)

    def _counterInput(self, name, channel, acquisition, source, rate, samples, *rest):
        return self._task(name, samples, SCAN_S, clock=self.made['TimerTask'])

    def _armDetector(self, *_args):
        self.detector['generation'] = self.manager.startInputTask(
            'APD', 'ci', 'Dev1/ctr1', 'finite', '/Dev1/Ctr0InternalOutput', 1e6,
            SAMPLES * TIMER_RATIO, True, 'ao/StartTrigger', 'PFI0')

    def _startDetector(self):
        thread = threading.Thread(target=self._readDetector, name='APDWorker', daemon=True)
        self.detector['thread'] = thread
        thread.start()

    def _readDetector(self):
        generation = self.detector['generation']
        try:
            while True:
                self.manager.readInputTask('APD', READ, generation=generation)
        except Exception:
            pass
        try:
            self.manager.inputTaskDone('APD', generation, completeScan=False)
        except Exception:
            pass

    def run(self):
        gate = np.ones(SAMPLES, bool)
        self.manager.runScan(
            {'scanSignalsDict': {'GalvoX': np.linspace(0.0, 0.5, SAMPLES),
                                 'STED': np.concatenate(([0.0], np.full(SAMPLES - 1, 2.0)))},
             'TTLCycleSignalsDict': {'L488': gate, 'STED': gate}},
            {'img_dims': [10, 10], 'phase_delay': 0, 'scan_time_step': 1e-5,
             'scan_samples_total': SAMPLES, 'n_linesteps': 1})
        time.sleep(0.3)   # playing, the detector reading

    def linesAtRest(self):
        lines = self.made.get('stopLinesTask')
        return lines is not None and not np.any(lines.writes[-1])

    def close(self):
        for task in self.driver.tasks.values():
            task._end('stopped')
        thread = self.detector.get('thread')
        if thread is not None:
            thread.join(15)


@pytest.fixture(params=[False, True], ids=['stop-waits-for-a-call', 'stop-aborts-a-call'])
def rig(request, monkeypatch):
    # A read's timeout floor is 10 s; 3 s keeps a starved read longer than a
    # task teardown's 2 s deadline, as on the rig, and the tests short.
    monkeypatch.setattr(nidaq_module, 'READ_TIMEOUT_FLOOR_S', 3.0)
    rig = _Rig(Driver(stopAborts=request.param))
    yield rig
    rig.close()


def test_a_stop_mid_scan_puts_every_line_to_rest_and_ends_at_once(qtbot, rig):
    rig.run()
    started = time.monotonic()
    assert rig.manager.stopScan(background=True)
    qtbot.waitUntil(lambda: 'done' in rig.ends, timeout=3000)
    assert time.monotonic() - started < 2.0         # not the scan's remaining time
    qtbot.wait(200)
    assert rig.ends == ['stopped', 'done']          # once
    assert rig.linesAtRest()
    assert np.all(rig.made['stopAnalogTask'].writes[-1][1] == 0.0)   # STED power off
    assert not rig.manager.busy and not rig.manager.tasks
    assert rig.manager.lastStop()['errors'] == []
    assert all(task.closed for name, task in rig.made.items())
    assert rig.driver.callsOnClosedTasks() == []


def test_a_detector_task_that_does_not_close_does_not_keep_a_line_on(qtbot, rig):
    rig.run()
    rig.made['APD'].failClose = FakeDaqError('APD: close failed', -50103)
    assert rig.manager.stopScan(background=True)
    qtbot.waitUntil(lambda: 'done' in rig.ends, timeout=5000)
    assert rig.ends == ['stopped', 'done']
    assert rig.linesAtRest()
    assert rig.manager.busy                         # fail-closed on the open task
    assert any('did not all close' in error for error in rig.manager.lastStop()['errors'])
    assert [entry for entry in rig.driver.callsOnClosedTasks()
            if entry[1] != 'APD'] == []


def test_a_failing_run_puts_its_lines_to_rest_before_its_detector_tasks(qtbot, rig):
    rig.run()
    rig.made['APD'].failClose = FakeDaqError('APD: close failed', -50103)
    rig.manager._terminalScanFailure(RuntimeError('a detector read failed'))
    assert rig.ends == ['failed']
    assert rig.linesAtRest()
    assert rig.manager.busy
    calls = [(entry[1], entry[2]) for entry in rig.driver.log]
    assert calls.index(('stopLinesTask', 'write')) < calls.index(('TimerTask', 'stop'))


def test_the_waiter_makes_no_call_on_a_task_being_closed(qtbot):
    module = nidaq_module
    driver = Driver()
    task = FakeTask(driver, 'ao', total=10, duration=SCAN_S)
    task.start()
    waiter = module.WaitThread()
    waiter.connect(task)
    thread = threading.Thread(target=waiter.run)
    thread.start()
    time.sleep(0.25)
    assert waiter.releaseTask()                     # out within a slice
    task.stop()
    task.close()
    thread.join(2)
    assert not thread.is_alive() and waiter.failure is None
    assert driver.callsOnClosedTasks() == []
    waits = [entry for entry in driver.log if entry[2].startswith('wait_until_done')]
    assert waits and all(entry[2] == f'wait_until_done({module._WAITER_SLICE_S})'
                         for entry in waits)
