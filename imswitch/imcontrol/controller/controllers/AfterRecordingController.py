import time

from imswitch.imcommon.framework import Signal
from imswitch.imcontrol.model import recording_actions
from imswitch.imcontrol.model.recording_action_runner import ActionRunner
from ..basecontrollers import ImConWidgetController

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
        self._closeDeadline = None
        self._closed = False
        self.sigReport.connect(self._deliver)
        self.runner = ActionRunner(
            loadActions=recording_actions.loadActions, setup=setupName,
            report=self.sigReport.emit, openInImProcess=self._openInImProcess)
        self._master.recordingManager.sigFilesWritten.connect(self._onFilesWritten)

    def setStatusLine(self, show):
        """``show(text, error)`` puts a message on the main window's status line."""
        self._statusLine = show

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
            self.runner.beginClose()

    def shutdownComplete(self):
        if self._closed or not self.runner.copyPending():
            return True
        if self._closeDeadline is not None and time.monotonic() < self._closeDeadline:
            return False
        self.runner.finishClose()
        self._closed = True
        return True
