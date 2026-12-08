"""Releasing a QThread's last Python reference only once it has really ended.

``QThread.isRunning()`` is already False while the thread is still in its
finish phase, where it deletes ``deleteLater``-ed workers that are Python
objects, which takes the GIL. Dropping the last reference to the thread then
runs ``~QThread`` (not GIL-releasing in PyQt5), which waits for that phase
with the GIL held: a permanent GUI freeze no Python watchdog can see.
``wait(0)`` is True only once the thread has ended, and releases the GIL.
"""
from __future__ import annotations

from qtpy import QtCore

_POLL_MS = 10


def threadEnded(thread) -> bool:
    """True once ``thread`` has fully ended (or no longer exists)."""
    try:
        return bool(thread.wait(0))
    except RuntimeError:
        return True


def afterThreadEnded(thread, release, intervalMs: int = _POLL_MS) -> None:
    """Call ``release()`` as soon as ``thread`` has fully ended.

    The thread stays referenced from here until then, so the caller may drop
    its own references at once.
    """
    def check():
        if threadEnded(thread):
            release()
        else:
            QtCore.QTimer.singleShot(intervalMs, check)

    check()
