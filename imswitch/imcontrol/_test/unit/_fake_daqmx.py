"""NI-DAQmx tasks that keep the driver's threading rules, for stop tests.

The other stand-ins let any thread into any task at any time, return from a
wait whatever its timeout, and keep answering after close. On the rig the
driver does none of that, and Stop went wrong exactly there. These tasks:

* play a finite waveform in real time (``duration`` seconds for ``total``
  samples) and say what they generated;
* serialise calls: a call on a task waits while another thread is inside a
  call on the same task (NI-DAQmx locks a task for the length of a call; with
  ``stopAborts=True`` stop and close instead end a wait or read in flight with
  -88709, as Abort does -- the tests hold under both);
* ``wait_until_done(timeout)`` raises -200560 when the time passes with the
  task still running and returns once it has finished or been stopped;
* a counter input read waits for samples of its sample clock (the timer task):
  with the clock stopped, a read in flight gets none and fails with -200284 at
  its timeout;
* every call on a closed task fails with -200088 (nidaqmx drops the handle on
  close), and is recorded so a test can say no such call was made;
* any native call can stall (``Driver.stall``): it holds its task for that
  long, or until ``Driver.releaseStalls`` -- as one stop did for 3.5 to 6.5 s
  on the rig, now and then, with no other call on the task;
* and ``stallThreadStarts`` makes starting a thread stall, as
  ``Thread.start`` did on the rig at the same moments.

``Driver.log`` lists ``(thread, task, call, outcome, seconds waited for the
task, seconds inside)`` for every call.
"""
import threading
import time

import numpy as np

WAIT_TIMEOUT = -200560
INVALID_TASK = -200088
RUNTIME_ABORTED = -88709
SAMPLES_NOT_AVAILABLE = -200284


class FakeDaqError(Exception):
    def __init__(self, message, code):
        super().__init__(f'{message} ({code})')
        self.error_code = code


class Driver:
    def __init__(self, *, stopAborts=False):
        self.stopAborts = stopAborts
        self.log = []
        self.tasks = {}
        self._logLock = threading.Lock()
        self._stalls = []                   # [task, call prefix, seconds, times left]
        self._released = threading.Event()

    def stall(self, task, call, seconds=None, *, times=1):
        """The next ``times`` calls on ``task`` whose name starts with
        ``call`` stay inside the driver ``seconds`` (None: until
        :meth:`releaseStalls`), holding the task as a real call does."""
        with self._logLock:
            self._stalls.append([task, call, seconds, times])

    def releaseStalls(self):
        self._released.set()

    def _stallFor(self, task, call):
        with self._logLock:
            for rule in self._stalls:
                if rule[0] == task and call.startswith(rule[1]) and rule[3] > 0:
                    rule[3] -= 1
                    return True, rule[2]
        return False, None

    def stallIn(self, task, call):
        stalls, seconds = self._stallFor(task, call)
        if stalls:
            self._released.wait(seconds)

    def record(self, *entry):
        with self._logLock:
            self.log.append((threading.current_thread().name,) + entry)

    def callsOnClosedTasks(self):
        return [entry for entry in self.log if entry[3] == INVALID_TASK]


class _Properties:
    def __init__(self, task, getters):
        self._task, self._getters = task, getters

    def __getattr__(self, name):
        getters = self.__dict__.get('_getters', {})
        if name not in getters:
            raise AttributeError(name)
        return self._task._call(f'get {name}', getters[name])


class FakeTask:
    def __init__(self, driver, name, *, total, duration, clock=None, rate=1e5):
        self.driver, self.name = driver, name
        self.total, self.duration, self.clock = int(total), float(duration), clock
        self.status = 'committed'
        self.writes = []
        self.closed = False
        self.consumed = 0
        self.failClose = None
        self._t0 = None
        self._frozen = None
        self._aborts = 0
        self._lock = threading.Lock()          # the driver's lock on this task
        self._changed = threading.Condition()  # the task's state changed
        self.out_stream = _Properties(self, {'total_samp_per_chan_generated': self.generated})
        self.timing = _Properties(self, {'samp_clk_rate': lambda: rate,
                                         'samp_clk_max_rate': lambda: 1e7})
        driver.tasks[name] = self

    def generated(self):
        if self._frozen is not None:
            return self._frozen
        if self._t0 is None:
            return 0
        if self.duration <= 0:
            return self.total
        return min(self.total, int((time.monotonic() - self._t0) / self.duration * self.total))

    # -- the driver's lock ------------------------------------------------
    def _call(self, call, fn):
        start = time.monotonic()
        with self._lock:
            entered = time.monotonic()
            try:
                if self.closed:
                    raise FakeDaqError(f'{self.name}: the task is not valid', INVALID_TASK)
                self.driver.stallIn(self.name, call)
                result = fn()
            except FakeDaqError as error:
                self.driver.record(self.name, call, error.error_code, entered - start,
                                   time.monotonic() - entered)
                raise
            self.driver.record(self.name, call, 'ok', entered - start, time.monotonic() - entered)
            return result

    def _block(self, ready, timeout, onTimeout):
        aborts = self._aborts
        deadline = None if timeout is None or timeout < 0 else time.monotonic() + timeout
        with self._changed:
            while True:
                if self._aborts != aborts:
                    raise FakeDaqError(f'{self.name}: aborted', RUNTIME_ABORTED)
                if ready():
                    return
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise onTimeout
                self._changed.wait(0.005 if remaining is None else min(0.005, remaining))

    def _interrupt(self):
        if self.driver.stopAborts:
            with self._changed:
                self._aborts += 1
                self._changed.notify_all()

    def _end(self, status):
        self._frozen = self.generated()
        self.status = status
        with self._changed:
            self._changed.notify_all()

    # -- the API the manager uses -----------------------------------------
    def write(self, data, auto_start=False):
        def write():
            self.writes.append(np.asarray(data))
            if auto_start:
                self._start()
        self._call('write', write)

    def _start(self):
        self.status, self._t0, self._frozen = 'running', time.monotonic(), None

    def start(self):
        self._call('start', self._start)

    def stop(self):
        self._interrupt()
        self._call('stop', lambda: self._end('stopped'))

    def close(self):
        if self.closed:
            return  # nidaqmx: a second close only warns
        self._interrupt()

        def close():
            if self.failClose is not None:
                raise self.failClose
            self._end('closed')
            self.closed = True
        self._call('close', close)

    def wait_until_done(self, timeout=10.0):
        def wait():
            self._block(lambda: self.status == 'stopped' or self.generated() >= self.total,
                        timeout, FakeDaqError(f'{self.name}: not done', WAIT_TIMEOUT))
        self._call(f'wait_until_done({timeout})', wait)

    def read(self, count, timeout=10.0):
        def read():
            ratio = self.total / max(1, self.clock.total) if self.clock is not None else 1

            def ready():
                clocked = self.clock.generated() if self.clock is not None else self.generated()
                return self.status == 'running' and int(clocked * ratio) - self.consumed >= count
            self._block(ready, timeout,
                        FakeDaqError(f'{self.name}: samples not available', SAMPLES_NOT_AVAILABLE))
            first = self.consumed
            self.consumed += count
            return np.arange(first, first + count, dtype=float)
        return self._call(f'read({count})', read)


def stallThreadStarts(monkeypatch, seconds, prefix=''):
    """From now on, starting a thread whose name starts with ``prefix`` takes
    ``seconds`` before the thread runs, and ``Thread.start`` waits for it --
    what the rig showed: ``Thread.start`` on the GUI thread waiting 4-6 s for
    a teardown thread to begin. Returns the names of the threads it held."""
    realStart = threading.Thread.start
    held = []

    def start(thread):
        if thread.name.startswith(prefix):
            held.append(thread.name)
            time.sleep(seconds)
        return realStart(thread)
    monkeypatch.setattr(threading.Thread, 'start', start)
    return held
