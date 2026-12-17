import time

from imswitch.imcommon.framework import Signal, Timer
from imswitch.imcontrol.model import recording_actions
from imswitch.imcontrol.model.recording_action_runner import ActionRunner
from imswitch.imcontrol.model.devices.acquisition_gate import get_acquisition_gate
from imswitch.imcontrol.model.stop_coordinator import stop_coordinator_of
from ..basecontrollers import ImConWidgetController

#: How often held scripts ask whether the instrument is idle yet.
HELD_POLL_MS = 1000

#: How long closing ImSwitch waits for queued copies before reporting them.
CLOSE_WAIT_S = 10.0


class AfterRecordingController(ImConWidgetController):
    """ API-only (no widget). Preferences > After recording… acts here: it
    follows ``RecordingManager.sigFilesWritten`` and hands each record to the
    :class:`ActionRunner`, which copies, opens or runs scripts as the user's
    saved actions say (see ``recording_actions``).

    Outcomes go to the log and to the main window's status line; a failure is
    never swallowed. ``closeEvent`` stops taking work and ``shutdownComplete``
    holds the close for at most ``CLOSE_WAIT_S`` seconds while copies finish,
    then reports the copies that were not made. """

    #: (level, text) from any thread; delivered on the GUI thread.
    sigReport = Signal(str, str)

    def __init__(self, *args, setupName=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._statusLine = None
        self._controllers = {}
        self._hookParticipant = None  # our hook script's entry in the common Stop (S5)
        self._otherScripts = set()  # ids of script runs somebody else started
        self._closeDeadline = None
        self._closed = False
        self.sigReport.connect(self._deliver)
        self.runner = ActionRunner(
            loadActions=recording_actions.loadActions, setup=setupName,
            report=self.sigReport.emit, openInImProcess=self._openInImProcess,
            runScript=self._runScript, isBusy=self._busyReason,
            isScriptModuleLoaded=self._scriptModuleLoaded)
        self._heldPoll = Timer()
        self._heldPoll.setInterval(HELD_POLL_MS)
        self._heldPoll.timeout.connect(self._releaseScripts)
        self._master.recordingManager.sigFilesWritten.connect(self._onFilesWritten)
        if self._moduleCommChannel is not None:
            self._moduleCommChannel.sigScriptRunStarted.connect(self._onScriptStarted)
            self._moduleCommChannel.sigScriptRunFinished.connect(self._onScriptFinished)

    def setStatusLine(self, show):
        """``show(text, error)`` puts a message on the main window's status line."""
        self._statusLine = show

    def setControllers(self, controllers):
        """The panel controllers (read only): which of them is recording or
        tiling decides whether a script may start."""
        self._controllers = controllers

    def _busyReason(self):
        """What is acquiring now, or None. Read-only. Looks at, in order:

        * the acquisition gate (every scan and recording holds a ticket);
        * the Recording panel (a lapse is busy between its timepoints too);
        * the Tiling panel;
        * every activity registered with the common Stop (Timelapse, Smart
          Pipeline, event-triggered runs, Lifetime, live reconstruction, ...):
          these hold no gate ticket between their snaps;
        * BFTimelapse and Autofocus, which take part in neither the gate nor
          the common Stop, asked directly;
        * a script somebody else runs.

        An acquisition of a plugin is covered only when it uses the gate or
        the common Stop.
        """
        active = get_acquisition_gate().active()
        if active:
            return f'the running {", ".join(active)}'
        recording = self._controllers.get('Recording')
        if recording is not None and (
                getattr(recording, 'recording', False)
                or getattr(recording, 'lapseCurrent', -1) >= 0):
            return 'the recording or lapse'
        tiling = self._controllers.get('Tiling')
        if tiling is not None and tiling.isTilingRunning():
            return 'the tiling run'
        coordinator = stop_coordinator_of(self._commChannel)
        if coordinator is not None:
            names = [p.name for p in coordinator.participants()
                     if p is not self._hookParticipant]
            if names:
                return f'the running {", ".join(dict.fromkeys(names))}'
        bfTimelapse = self._controllers.get('BFTimelapse')
        if bfTimelapse is not None and getattr(
                bfTimelapse, '_BFTimelapseController__running', False):
            return 'the running brightfield timelapse'
        autofocus = self._controllers.get('Autofocus')
        if autofocus is not None and getattr(autofocus, '_focusing', False):
            return 'the running autofocus'
        if self._otherScripts:
            return 'the running script'
        return None

    def _scriptModuleLoaded(self):
        channel = self._moduleCommChannel
        return channel is not None and channel.isModuleRegistered('imscripting')

    def discardHeld(self):
        """The After recording dialog's escape from a hold: drop held script runs."""
        count = self.runner.discardHeld()
        self._syncPoll()
        return count

    def _runScript(self, path, inputs, requestId):
        self._moduleCommChannel.sigRunScriptFile.emit(path, inputs, requestId)

    def _onScriptStarted(self, result):
        if result.request_id != self.runner._scriptRequest:
            self._otherScripts.add(result.id)

    def _onScriptFinished(self, result):
        self._otherScripts.discard(result.id)
        ok = getattr(getattr(result, 'status', None), 'value', '') == 'succeeded'
        self.runner.scriptFinished(result.request_id, ok, result.error or '')
        self._syncPoll()

    def _releaseScripts(self):
        self.runner.releaseScripts()
        self._syncPoll()

    def _syncPoll(self):
        wanted = self.runner.heldScripts() > 0
        if wanted and not self._heldPoll.isActive():
            self._heldPoll.start()
        elif not wanted and self._heldPoll.isActive():
            self._heldPoll.stop()

    def _openInImProcess(self, paths):
        """ Asks ImProcess to open ``paths``; False when it is not loaded. """
        channel = self._moduleCommChannel
        if channel is None or not channel.isModuleRegistered('improcess'):
            return False
        channel.sigOpenInImProcess.emit(list(paths))
        return True

    def _onFilesWritten(self, record):
        try:
            self.runner.onFilesWritten(record)
            self._syncPoll()
        except Exception:
            self._logger.error('After-recording actions failed', exc_info=True)
            self.sigReport.emit('error', 'After recording: the actions could not be run '
                                         '(see the log).')

    def _deliver(self, level, text):
        {'info': self._logger.info, 'warning': self._logger.warning}.get(
            level, self._logger.error)(text)
        if self._statusLine is not None:
            try:
                self._statusLine(text, level != 'info')
            except Exception:
                self._logger.error('Could not show the after-recording status', exc_info=True)

    def closeEvent(self):
        if self._closeDeadline is None:
            self._closeDeadline = time.monotonic() + CLOSE_WAIT_S
            self._heldPoll.stop()
            self.runner.beginClose()

    def shutdownComplete(self):
        if self._closed or not self.runner.copyPending():
            return True
        if self._closeDeadline is not None and time.monotonic() < self._closeDeadline:
            return False
        self.runner.finishClose()
        self._closed = True
        return True
