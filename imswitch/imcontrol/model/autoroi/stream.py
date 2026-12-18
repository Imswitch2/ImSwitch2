"""A worker thread that runs the session on the newest frame only.

The GUI thread offers frames (:meth:`LatestFrameWorker.offer`, never
blocks; an older frame still waiting is replaced and counted as dropped);
the worker processes the newest one and hands the result to ``deliver``
(called on the worker thread: the controller marshals it to the GUI). A
frame that fails to process is reported through ``on_error`` and the
worker goes on with the next.
"""

from __future__ import annotations

import threading

import numpy as np


class LatestFrameWorker:
    def __init__(self, process, deliver, on_error=None, name: str = "auto-roi"):
        self._process = process
        self._deliver = deliver
        self._on_error = on_error
        self._condition = threading.Condition()
        self._frame = None
        self._stopped = False
        self.offered = 0
        self.dropped = 0
        self.processed = 0
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    def offer(self, frame) -> None:
        array = np.array(frame, copy=True)       # the detector hands out its latched buffer
        with self._condition:
            if self._stopped:
                return
            self.offered += 1
            if self._frame is not None:
                self.dropped += 1
            self._frame = array
            self._condition.notify_all()

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._frame is None and not self._stopped:
                    self._condition.wait()
                if self._stopped:
                    return
                frame, self._frame = self._frame, None
            try:
                result = self._process(frame)
            except Exception as error:   # keep the stream alive; the panel shows why
                if self._on_error is not None:
                    self._on_error(error)
                continue
            self.processed += 1
            try:
                self._deliver(result)
            except Exception as error:   # a failed delivery must not end the stream either
                if self._on_error is not None:
                    self._on_error(error)

    def stop(self, timeout: float = 2.0) -> bool:
        """Stop and wait for the thread; True when it ended."""
        with self._condition:
            self._stopped = True
            self._frame = None
            self._condition.notify_all()
        self._thread.join(timeout)
        return not self._thread.is_alive()
