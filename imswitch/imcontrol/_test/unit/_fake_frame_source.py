"""A minimal detectors manager a RecordingManager can record from.

The test queues frames with :meth:`FakeDetector.push`; ``readChunk`` hands them
out, so the test decides exactly which frames, of which shape, the recording
sees and when.
"""
import threading

import numpy as np


class FakeDetector:
    isScanDriven = False

    def __init__(self, name, shape=(6, 8), dtype=np.uint16):
        self.name = name
        self._shape = tuple(shape)          # (Y, X) of produced frames
        self.dtype = np.dtype(dtype)
        self.pixelSizeUm = [1.0, 0.5, 0.5]
        self.parameters = {}
        self._lock = threading.Lock()
        self._queue = []

    @property
    def shape(self):
        # DetectorManager.shape is (X, Y)
        return (self._shape[1], self._shape[0])

    def setFrameShape(self, shape):
        """What an ROI or binning change does to the frames that follow."""
        self._shape = tuple(shape)

    def push(self, n=1, value=None):
        with self._lock:
            for _ in range(n):
                v = len(self._queue) if value is None else value
                self._queue.append(np.full(self._shape, v, self.dtype))

    def startChunkConsumer(self, name, kind=None):
        with self._lock:
            self._queue.clear()

    def releaseChunkConsumer(self, name):
        pass

    def readChunk(self, name):
        with self._lock:
            out, self._queue = self._queue, []
        return out


class _Handle:
    pass


class FakeDetectorsManager:
    def __init__(self, detectors):
        self._d = {d.name: d for d in detectors}

    def __getitem__(self, name):
        return self._d[name]

    def acquire(self, names, purpose=None):
        return _Handle()

    def release(self, handle):
        pass

    def execOnAll(self, func, *, condition=None):
        return {n: func(d) for n, d in self._d.items()}
