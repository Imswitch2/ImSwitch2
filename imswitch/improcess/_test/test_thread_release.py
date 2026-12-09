"""A QThread's references go only once it has really ended: ``isRunning()`` is
already False in its finish phase, where ``~QThread`` would wait with the GIL
held (real threads, offscreen)."""

import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy import QtCore  # noqa: E402

from imswitch.improcess.controller.thread_release import afterThreadEnded, threadEnded  # noqa: E402


def test_release_waits_for_the_finish_phase(qtbot):
    entered, leave = threading.Event(), threading.Event()
    thread = QtCore.QThread()
    thread.finished.connect(lambda: (entered.set(), leave.wait(10)), QtCore.Qt.DirectConnection)
    thread.start()
    thread.quit()
    released = []
    try:
        assert entered.wait(5)
        assert not thread.isRunning()        # Qt says it is done ...
        assert not threadEnded(thread)       # ... but it has not ended
        afterThreadEnded(thread, lambda: released.append(True), intervalMs=5)
        qtbot.wait(100)
        assert released == []
    finally:
        leave.set()
    qtbot.waitUntil(lambda: released == [True], timeout=5000)
    assert threadEnded(thread)


def test_an_ended_or_never_started_thread_is_released_at_once():
    released = []
    afterThreadEnded(QtCore.QThread(), lambda: released.append(True))
    assert released == [True]
