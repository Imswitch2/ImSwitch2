"""Diagnostics for a GUI that stops responding.

Two independent tools, both cheap and both safe to leave in a release:

* :class:`GuiStallWatchdog` -- off by default.  While armed, a heartbeat timer
  on the GUI thread says the event loop is alive; a plain Python thread notices
  when it has not for ``thresholdS`` seconds and writes the main thread's stack
  (and every other thread's) to a file in the log folder, again every
  ``thresholdS`` while the stall lasts, then logs how long it was.  It is the
  tool for "the window went 'not responding' and I do not know where": the
  first dump names the call the GUI thread is sitting in.

* :func:`timedStep` -- a context manager that logs one INFO line per named step
  with its duration and the thread it ran on, so one log from a rig shows where
  the time of a multi-step sequence (a scan stop) went.

Enable the watchdog with ``IMSWITCH_GUI_STALL_SECONDS=2`` in the environment or
``imswitch --gui-stall-seconds 2``; dumps land in
``<ImSwitch user folder>/logs/gui_stall.log`` and each stall also logs a
WARNING line to the normal log.

On 64-bit Windows the armed watchdog also captures the *native* stacks of
every thread once a stall has lasted ``IMSWITCH_GUI_STALL_NATIVE_SECONDS``
(2 s by default; 0 turns it off): which DLL each thread is in and who holds
the loader lock -- what a Python stack cannot show when the GUI sits in a
driver or in the start of a thread. The capture runs in a separate process
(:mod:`.native_stacks`), at most once every 5 minutes and 10 times per
session, and stops when ``logs/native_stalls`` holds 300 MB; it writes a
``.txt`` report, its ``.json`` and a small ``.dmp`` there.
"""
import contextlib
import logging
import os
import subprocess
import sys
import threading
import time
import traceback
import json
from datetime import datetime

from qtpy import QtCore

_logger = logging.getLogger('imswitch.gui_diagnostics')

ENV_STALL_SECONDS = 'IMSWITCH_GUI_STALL_SECONDS'
STALL_LOG_NAME = 'gui_stall.log'
ENV_NATIVE_SECONDS = 'IMSWITCH_GUI_STALL_NATIVE_SECONDS'
NATIVE_FOLDER_NAME = 'native_stalls'
NATIVE_AFTER_S = 2.0
NATIVE_MIN_INTERVAL_S = 300.0
NATIVE_MAX_COUNT = 10
NATIVE_MAX_BYTES = 300 * 1024 * 1024
_NATIVE_STACKS_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     'native_stacks.py')

#: Steps shorter than this are logged at DEBUG, not INFO: the INFO log of a
#: sequence that went well stays short, and the one that did not shows every
#: step that cost real time.
STEP_INFO_THRESHOLD_S = 0.005


@contextlib.contextmanager
def timedStep(sequence, step, logger=None):
    """Log ``sequence`` / ``step`` with its duration and thread when it ends.

    Never raises on its own account and never swallows an exception of the
    wrapped step.  A step that raises is logged as such, with its duration.
    """
    log = logger or _logger
    started = time.monotonic()
    failed = False
    try:
        yield
    except BaseException:
        failed = True
        raise
    finally:
        duration = time.monotonic() - started
        level = (logging.INFO if duration >= STEP_INFO_THRESHOLD_S or failed
                 else logging.DEBUG)
        try:
            log.log(level, '[%s] step "%s" took %.1f ms on thread %s%s',
                    sequence, step, duration * 1000.0,
                    threading.current_thread().name,
                    ' (raised)' if failed else '')
        except Exception:  # a logging failure must never break a stop
            pass


def stallThresholdFromEnvironment(environ=None):
    """Seconds from ``IMSWITCH_GUI_STALL_SECONDS``, or ``None`` when unset or
    not a positive number."""
    raw = (environ if environ is not None else os.environ).get(ENV_STALL_SECONDS, '')
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def nativeAfterFromEnvironment(environ=None):
    """Seconds of stall after which native stacks are captured
    (``IMSWITCH_GUI_STALL_NATIVE_SECONDS``, default 2); None when it is 0 or
    not a number."""
    raw = (environ if environ is not None else os.environ).get(ENV_NATIVE_SECONDS)
    if raw is None or raw == '':
        return NATIVE_AFTER_S
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _formatStack(frame):
    return ''.join(traceback.format_stack(frame))


class GuiStallWatchdog:
    """Dump the GUI thread's stack when it stops pumping events.

    Construct on the GUI thread (the heartbeat timer lives there), then
    :meth:`start`.  ``dumpPath`` is appended to, never truncated.
    """

    def __init__(self, thresholdS, dumpPath, *, heartbeatMs=None, pollS=None,
                 nativeAfterS='environment', nativeFolder=None, launcher=None):
        self.thresholdS = float(thresholdS)
        if self.thresholdS <= 0:
            raise ValueError('The stall threshold must be positive.')
        self.dumpPath = dumpPath
        self._heartbeatMs = int(heartbeatMs or max(20, min(250, self.thresholdS * 1000 / 5)))
        self._pollS = float(pollS or max(0.01, min(0.25, self.thresholdS / 5)))
        self._lastBeat = time.monotonic()
        self._mainId = threading.get_ident()
        self._stop = threading.Event()
        self._thread = None
        self._timer = QtCore.QTimer()
        self._timer.setInterval(self._heartbeatMs)
        self._timer.timeout.connect(self._beat)
        #: Stall durations seen so far (seconds), for tests and diagnostics.
        self.stalls = []
        self.dumpCount = 0
        # Native capture (64-bit Windows): after how long a stall, where,
        # how (the helper process is started by ``launcher``), and when last.
        self.nativeAfterS = (nativeAfterFromEnvironment() if nativeAfterS == 'environment'
                             else nativeAfterS)
        self.nativeFolder = nativeFolder or os.path.join(
            os.path.dirname(os.path.abspath(dumpPath)), NATIVE_FOLDER_NAME)
        self.nativeSupported = sys.platform == 'win32' and sys.maxsize > 2 ** 32
        self.nativeMinIntervalS = NATIVE_MIN_INTERVAL_S
        self.nativeMaxCount = NATIVE_MAX_COUNT
        self.nativeMaxBytes = NATIVE_MAX_BYTES
        self._launch = launcher or _launchDetached
        #: False while the app is still starting: building the windows keeps
        #: the GUI thread busy for seconds, and a capture spent there would
        #: use up the rate limit before the first real stall.
        self.nativeArmed = True
        self._lastNative = None
        #: The native captures started (their commands), for tests.
        self.nativeCaptures = []
        self._mainNativeId = threading.get_native_id()

    def _beat(self):
        self._lastBeat = time.monotonic()

    def start(self):
        if self._thread is not None:
            return self
        self._lastBeat = time.monotonic()
        self._timer.start()
        self._thread = threading.Thread(
            target=self._watch, name='GuiStallWatchdog', daemon=True)
        self._thread.start()
        _logger.info('GUI stall watchdog armed: threshold %.1f s, dumps to %s',
                     self.thresholdS, self.dumpPath)
        return self

    def stop(self):
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(2.0)
        try:
            self._timer.stop()
        except RuntimeError:
            pass

    def _watch(self):
        stallStart = None
        nextDump = None
        nativeTried = False
        while not self._stop.wait(self._pollS):
            now = time.monotonic()
            idle = now - self._lastBeat
            if idle >= self.thresholdS:
                if stallStart is None:
                    stallStart = self._lastBeat
                    nextDump = now
                    nativeTried = False
                if now >= nextDump:
                    self._dump(now - stallStart)
                    nextDump = now + self.thresholdS
                if (not nativeTried and self.nativeAfterS is not None
                        and now - stallStart >= self.nativeAfterS):
                    nativeTried = True
                    self._captureNative(now - stallStart)
            elif stallStart is not None:
                duration = now - stallStart
                self.stalls.append(duration)
                _logger.warning('GUI thread was unresponsive for %.1f s '
                                '(stacks in %s)', duration, self.dumpPath)
                self._write(f'--- GUI thread responsive again after {duration:.1f} s ---\n\n')
                stallStart = None

    def _dump(self, stalledS):
        frames = sys._current_frames()
        names = {t.ident: t.name for t in threading.enumerate()}
        parts = [f'=== {datetime.now().isoformat(timespec="seconds")} GUI thread '
                 f'not pumping events for {stalledS:.1f} s ===\n']
        mainFrame = frames.get(self._mainId)
        if mainFrame is not None:
            parts.append(f'--- main thread ({names.get(self._mainId, "?")}) ---\n')
            parts.append(_formatStack(mainFrame))
        for ident, frame in frames.items():
            if ident in (self._mainId, threading.get_ident()):
                continue
            parts.append(f'--- thread {names.get(ident, ident)} ---\n')
            parts.append(_formatStack(frame))
        parts.append('\n')
        self.dumpCount += 1
        _logger.warning('GUI thread has not returned to the event loop for %.1f s; '
                        'stack dump %d written to %s', stalledS, self.dumpCount,
                        self.dumpPath)
        self._write(''.join(parts))

    def _nativeBytes(self):
        total = 0
        try:
            for entry in os.scandir(self.nativeFolder):
                if entry.is_file():
                    total += entry.stat().st_size
        except OSError:
            pass
        return total

    def _captureNative(self, stalledS):
        """Start the helper process that captures the native stacks of this
        process (64-bit Windows; rate- and size-limited). Never raises and
        never waits for it."""
        try:
            if not self.nativeSupported or not self.nativeArmed:
                return None
            now = time.monotonic()
            if len(self.nativeCaptures) >= self.nativeMaxCount:
                return None
            if (self._lastNative is not None
                    and now - self._lastNative < self.nativeMinIntervalS):
                return None
            if self._nativeBytes() >= self.nativeMaxBytes:
                return None
            self._lastNative = now
            os.makedirs(self.nativeFolder, exist_ok=True)
            names = {}
            for thread in threading.enumerate():
                nativeId = getattr(thread, 'native_id', None)
                if nativeId is not None:
                    names[str(nativeId)] = thread.name
            names[str(self._mainNativeId)] = 'MainThread (GUI)'
            namesPath = os.path.join(
                self.nativeFolder,
                f'threads-{datetime.now().strftime("%Y%m%d-%H%M%S")}-{os.getpid()}.json')
            with open(namesPath, 'w', encoding='utf-8') as handle:
                json.dump(names, handle)
            command = [sys.executable, '-I', _NATIVE_STACKS_SCRIPT, 'capture',
                       str(os.getpid()), self.nativeFolder, namesPath, f'{stalledS:.1f}']
            self._launch(command)
            self.nativeCaptures.append(command)
            _logger.warning('GUI stalled %.1f s: capturing the native stacks of every '
                            'thread to %s (%d of at most %d this session)', stalledS,
                            self.nativeFolder, len(self.nativeCaptures),
                            self.nativeMaxCount)
            return command
        except Exception:
            _logger.error('Could not start the native stack capture', exc_info=True)
            return None

    def _write(self, text):
        try:
            os.makedirs(os.path.dirname(self.dumpPath), exist_ok=True)
            with open(self.dumpPath, 'a', encoding='utf-8') as handle:
                handle.write(text)
        except OSError:
            _logger.error('Could not write the GUI stall dump to %s', self.dumpPath,
                          exc_info=True)


def _launchDetached(command):
    """Start the capture helper without a window, without waiting for it and
    without symbol-server settings (no network waits in it)."""
    environment = {key: value for key, value in os.environ.items()
                   if key not in ('_NT_SYMBOL_PATH', '_NT_ALT_SYMBOL_PATH')}
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, env=environment,
                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def startGuiStallWatchdog(thresholdS, logFolder):
    """Arm a watchdog writing ``<logFolder>/gui_stall.log``; ``None`` when
    ``thresholdS`` is not a positive number."""
    if thresholdS is None or thresholdS <= 0:
        return None
    global _startupWatchdog
    watchdog = GuiStallWatchdog(thresholdS, os.path.join(logFolder, STALL_LOG_NAME))
    watchdog.nativeArmed = False
    _startupWatchdog = watchdog
    return watchdog.start()


_startupWatchdog = None


def armNativeCaptureOnceRunning():
    """Call right before the application's event loop starts: native
    captures of the watchdog armed by :func:`startGuiStallWatchdog` begin
    with the first event the loop handles, so the busy seconds of start-up
    (which the stall log still records) do not use one up."""
    watchdog = _startupWatchdog
    if watchdog is None:
        return

    def arm():
        watchdog.nativeArmed = True
    QtCore.QTimer.singleShot(0, arm)
