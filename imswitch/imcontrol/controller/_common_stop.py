"""How a panel's activity takes part in the common Stop (docs/gui.rst, "Stop").

The scan, Recording and Tiling controllers wire themselves by hand; a panel
that runs one activity of its own -- a timelapse, a smart pipeline, an
event-triggered acquisition, a lifetime run, a live reconstruction -- uses
:class:`CommonStopMember`::

    self._commonStop = CommonStopMember(
        self, 'Timelapse', unit='timepoint',
        requestGraceful=self._stopAfterTimepoint, requestNow=self._stopNow,
        drives=True, alive=lambda: self._run is not None,
        show=self._widget.setStopState)

    # Start:   refusal = self._commonStop.refusal('The timelapse')
    #          ...; self._commonStop.begin()
    # The end: self._commonStop.end()          (every path, idempotent)
    # Stop button: self._commonStop.clicked(fallback=self._ownStop)
"""

import threading

from qtpy import QtCore

from imswitch.imcontrol.model.stop_coordinator import (
    AUTO, GRACEFUL, NOW, request_common_stop, start_refusal, stop_coordinator_of,
)


class CommonStopMember:
    """One activity of ``controller`` registered with the common Stop."""

    def __init__(self, controller, name, *, requestNow, requestGraceful=None,
                 unit=None, drives=False, alive=None, show=None):
        self._controller = controller
        self.name = name
        self.unit = unit
        self._requestGraceful = requestGraceful
        self._requestNow = requestNow
        self.drives = drives
        self._alive = alive
        self._show = show
        self._participant = None
        self._shown = False
        self._lock = threading.Lock()
        channel = self._channel()
        signal = getattr(channel, 'sigStopStateChanged', None)
        if signal is not None:
            try:
                signal.connect(self.onStateChanged)
            except Exception:
                pass

    def _channel(self):
        return self._controller.__dict__.get('_commChannel')

    @property
    def participant(self):
        return self._participant

    def refusal(self, what) -> str:
        """'' when the activity may start, else why not (a stop is pending)."""
        return start_refusal(self._channel(), what)

    def begin(self, parent=AUTO):
        """Register for the run that is starting (idempotent per run)."""
        coordinator = stop_coordinator_of(self._channel())
        if coordinator is None:
            return None
        self.end()
        unit = self.unit() if callable(self.unit) else self.unit
        participant = coordinator.register(
            self.name, unit=unit,
            requestGraceful=(self._wrap(self._requestGraceful, GRACEFUL)
                             if self._requestGraceful is not None else None),
            requestNow=self._wrap(self._requestNow, NOW),
            parent=parent, drives=self.drives, alive=self._alive)
        with self._lock:
            self._participant = participant
        return participant

    def end(self):
        """The activity ended, however: the common Stop is done with it."""
        with self._lock:
            participant, self._participant = self._participant, None
        if participant is not None:
            participant.end()
        if self._shown:
            self._display('idle', '')

    def clicked(self, fallback=None):
        """The panel's Stop: the common Stop, else (nothing registered) its
        own ``fallback`` stop."""
        try:
            return request_common_stop(self._channel(), fallback=fallback)
        except Exception:
            logger = getattr(self._controller, '_logger', None)
            if logger is not None:
                logger.error('Stop failed', exc_info=True)
            return None

    def onStateChanged(self):
        participant = self._participant
        coordinator = stop_coordinator_of(self._channel())
        if participant is not None and coordinator is not None and participant.stopping:
            state = coordinator.state()
            if state.stage == GRACEFUL:
                self._display('graceful', state.buttonText())
            elif participant.nowFailed:
                self._display('failed', participant.failureMessage)
            else:
                self._display('stopping', state.buttonText())
            return
        if self._shown:
            self._display('idle', '')

    def _display(self, state, message):
        self._shown = state != 'idle'
        if self._show is None:
            return
        try:
            self._show(state, message)
        except Exception:
            logger = getattr(self._controller, '_logger', None)
            if logger is not None:
                logger.error('Could not show the stop state', exc_info=True)

    def _wrap(self, callback, kind):
        """Run the activity's stop on its controller's thread: at once when
        asked there (a click, the API), else queued; a queued stop that fails
        reports itself."""
        controller = self._controller

        def call():
            try:
                onThread = QtCore.QThread.currentThread() is controller.thread()
            except Exception:
                onThread = True
            if onThread:
                return callback()
            participant = self._participant

            def run():
                try:
                    ok = callback()
                except Exception as error:
                    ok = False
                    message = str(error)
                else:
                    message = ''
                if ok is False and participant is not None:
                    participant.reportFailure(kind, message)
            invoke = getattr(controller, '_invokeOnControllerThread', None)
            if callable(invoke):
                invoke(run)
            else:
                run()
            return True
        return call


class _NoMember:
    """What a controller without a member (a test shell) has: no refusal,
    nothing registered, its own stop on a click."""

    participant = None

    def refusal(self, what):
        return ''

    def begin(self, parent=AUTO):
        return None

    def end(self):
        pass

    def clicked(self, fallback=None):
        if fallback is not None:
            fallback()
        return None


_NO_MEMBER = _NoMember()


def commonStopOf(controller):
    """``controller``'s :class:`CommonStopMember`, or a no-op stand-in."""
    member = getattr(controller, '__dict__', {}).get('_commonStop')
    return member if member is not None else _NO_MEMBER


__all__ = ['CommonStopMember', 'commonStopOf']
