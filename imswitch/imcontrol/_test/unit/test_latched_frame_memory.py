"""The frame a detector latches for the live view must not keep a whole
block of camera frames alive, and a recording says in the log what holds
memory when it ends.

A camera driver hands a drain over as one array (the real Hamamatsu driver
stacks every frame since the last drain: gigabytes after a backlog). The
latched latest frame used to be a view of it, so the block stayed in memory
until the next drain although its frames had long been written (RAM that
stayed high after a scan, reported from a MoNaLISA rig 2026-12-15).
"""

import logging
from threading import Lock
from types import SimpleNamespace

import numpy as np

from imswitch.imcontrol.model.managers.detectors.DetectorManager import (
    DetectorManager,
)
from imswitch.imcontrol.model.managers.RecordingManager import (
    memoryAfterRecordingLine,
)

FRAME = (64, 64)


class _BlockCamera(DetectorManager):
    """A camera whose drain is one stacked array, as the real drivers give."""

    def __init__(self):  # noqa: D107 -- deliberately not calling super()
        self._chunkConsumers = {}
        self._chunkConsumersWarned = set()
        self._chunkConsumersOverflowed = set()
        self._chunkConsumersLock = Lock()
        self._DetectorManager__logger = logging.getLogger('test.BlockCamera')
        self._pending = 0

    def getChunk(self):
        n, self._pending = self._pending, 0
        return np.arange(n * FRAME[0] * FRAME[1], dtype=np.uint16).reshape((n,) + FRAME)

    def getLatestFrame(self):
        return np.zeros(FRAME, dtype=np.uint16)

    def flushBuffers(self):
        self._pending = 0

    def crop(self, hpos, vpos, hsize, vsize):
        pass

    def startAcquisition(self):
        pass

    def stopAcquisition(self):
        pass

    @property
    def pixelSizeUm(self):
        return [1, 1, 1]


def _latched(detector):
    return (detector.__dict__['_DetectorManager__image'], detector.__dict__['_latestRawImage'])


def test_the_latched_frame_does_not_keep_its_block_of_frames_alive():
    camera = _BlockCamera()
    camera.startChunkConsumer('RecordingManager')
    camera._pending = 100
    frames = camera.readChunk('RecordingManager')
    assert len(frames) == 100
    expected = np.array(frames[-1])
    del frames

    frameBytes = FRAME[0] * FRAME[1] * 2
    for latched in _latched(camera):
        assert latched.base is None, 'the latch is a view of the drained block'
        assert latched.nbytes == frameBytes
        np.testing.assert_array_equal(latched, expected)
    assert camera.memoryHeld()['latest frame'] <= 2 * frameBytes


def test_a_frame_that_owns_its_memory_is_latched_without_a_copy():
    camera = _BlockCamera()
    own = [np.full(FRAME, 7, dtype=np.uint16)]
    camera.getChunk = lambda: own
    camera.readChunk('RecordingManager')
    assert _latched(camera)[0] is own[0]


def test_memory_held_counts_frames_waiting_for_a_consumer():
    camera = _BlockCamera()
    camera.startChunkConsumer('RecordingManager')
    camera.startChunkConsumer('BeadRec')
    camera._pending = 10
    camera.readChunk('RecordingManager')          # BeadRec has not read its ten
    held = camera.memoryHeld()
    assert held['consumer queues'] >= 10 * FRAME[0] * FRAME[1] * 2
    camera.releaseChunkConsumer('BeadRec')
    assert camera.memoryHeld()['consumer queues'] == 0


def test_the_memory_line_names_each_detector_and_what_holds_its_memory():
    gib = 1024 ** 3
    detectors = {
        'Green': SimpleNamespace(memoryHeld=lambda: {
            'consumer queues': 0, 'latest frame': 8 * 1024 ** 2, 'driver frame ring (reserved)': 4 * gib}),
        'Red': SimpleNamespace(memoryHeld=lambda: {'consumer queues': 0, 'latest frame': 0}),
    }
    manager = SimpleNamespace(detectorsManager=detectors,
                              heldMemoryRecordingBytes=lambda: 2 * gib)
    line = memoryAfterRecordingLine(manager, ['Green', 'Red'])
    assert line.startswith('Memory after the recording: process holds ')
    assert 'Green: latest frame 8.0 MiB, driver frame ring (reserved) 4.0 GiB' in line
    assert 'Red: nothing' in line
    assert 'recordings kept in memory: 2.0 GiB' in line
    assert 'Accounted for by the recording side, 6.0 GiB' in line


def test_the_memory_line_survives_a_detector_that_cannot_say():
    def broken():
        raise RuntimeError('no such attribute')
    manager = SimpleNamespace(
        detectorsManager={'Old': SimpleNamespace(memoryHeld=broken)},
        heldMemoryRecordingBytes=lambda: 0)
    line = memoryAfterRecordingLine(manager, ['Old', 'Gone'])
    assert 'recordings kept in memory' in line and 'Old' not in line


def test_the_memory_line_covers_detectors_that_were_not_recorded():
    class _Detectors(dict):
        def getAllDeviceNames(self):
            return list(self)
    detectors = _Detectors(
        Green=SimpleNamespace(memoryHeld=lambda: {'latest frame': 1024 ** 2}),
        Widefield=SimpleNamespace(memoryHeld=lambda: {'consumer queues': 3 * 1024 ** 2}))
    manager = SimpleNamespace(detectorsManager=detectors, heldMemoryRecordingBytes=lambda: 0)
    line = memoryAfterRecordingLine(manager, ['Green'])
    assert 'Green: latest frame 1.0 MiB' in line
    assert 'Widefield: consumer queues 3.0 MiB' in line
