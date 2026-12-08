"""Frame retention follows whether anything drains the camera.

The focus-lock camera is read only through ``getLatestFrame`` (about 50 Hz) and
nothing drains its queue; a fast free-running camera used to fill and churn a
256-frame queue anyway. These tests pin the behaviour: with no registered chunk
consumer only the newest frame is kept, with one (a recording) every frame is
kept up to the bound, and the switch between the two never leaks a backlog.
"""

import logging

import numpy as np

from imswitch.imcontrol.model.SetupInfo import DetectorInfo
from imswitch_device_tis._frame_queue import FrameQueue
from imswitch_device_tis._ic4_driver import _QueueListener
from imswitch_device_tis.detectors import TISCameraIC4Manager


class _Log:
    def __init__(self):
        self.warnings = []

    def warning(self, message, *args, **kwargs):
        self.warnings.append(message)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _manager(**props):
    props = {'cameraSerial': 'MOCK_TIS_33UX250', 'pixelFormat': 'Mono16', **props}
    info = DetectorInfo(
        analogChannel=None, digitalLine=None, managerName='tis.camera-ic4',
        managerProperties=props, forAcquisition=True,
    )
    return TISCameraIC4Manager(info, 'TISCam')


def _id(frame):
    """Frame number of a mock frame (pixel [0, 0] is its per-frame offset)."""
    return int(frame[0, 0])


# --- FrameQueue ---------------------------------------------------------------


def test_idle_queue_holds_one_frame_however_many_arrive():
    log = _Log()
    q = FrameQueue(maxlen=8, logger=log, retaining=False)

    for i in range(10_000):
        q.push(np.full((2, 2), i))

    assert len(q) == 1
    assert q.latest()[0, 0] == 9_999
    assert q.dropped == 0 and log.warnings == []
    assert [f[0, 0] for f in q.drain()] == [9_999]


def test_overflow_is_reported_once_per_interval_with_the_count():
    log, clock = _Log(), _Clock()
    q = FrameQueue(maxlen=2, logger=log, warn_interval_s=10, clock=clock)

    for i in range(1_000):
        q.push(i)
    assert len(log.warnings) == 1

    clock.now += 9
    for i in range(1_000):
        q.push(i)
    assert len(log.warnings) == 1, 'must stay quiet inside the interval'

    clock.now += 2
    q.push(0)
    assert len(log.warnings) == 2
    assert '1998 oldest' in log.warnings[1]
    assert q.dropped == 1_999


def test_switching_mode_drops_the_pending_backlog_but_keeps_latest():
    q = FrameQueue(maxlen=8, retaining=True)
    for i in range(5):
        q.push(i)

    q.set_retaining(False)
    assert len(q) == 0 and q.latest() == 4

    q.push(7)
    q.set_retaining(True)
    assert q.drain() == [], 'a new reader must not see the idle-time frame'
    q.set_retaining(True)  # same mode again is a no-op
    q.push(8)
    q.set_retaining(True)
    assert q.drain() == [8]


# --- Manager: who reads decides what is kept -----------------------------------


def test_flood_with_no_reader_keeps_one_frame_and_the_newest_is_latest(caplog):
    mgr = _manager(maxQueuedFrames=8)
    try:
        mgr.startAcquisition()
        with caplog.at_level(logging.WARNING):
            mgr._camera.simulate_hardware_trigger(60)

        assert mgr._camera.queued_frame_count == 1
        assert mgr._camera.dropped_frame_count == 0
        assert not [r for r in caplog.records if 'queue full' in r.getMessage()]
        newest = mgr.getLatestFrame()
        assert newest.shape == (2048, 2448)
        assert np.array_equal(newest, mgr.getLatestFrameShared())
        assert newest is mgr._camera.latest_frame()
        mgr._camera.simulate_hardware_trigger(1)
        assert _id(mgr.getLatestFrame()) != _id(newest)
    finally:
        mgr.finalize()


def test_recording_style_reader_gets_every_frame_in_order():
    mgr = _manager()
    try:
        mgr.startAcquisition()
        mgr.startChunkConsumer('RecordingManager')
        got = []
        for _ in range(4):
            mgr._camera.simulate_hardware_trigger(10)
            mgr.getLatestFrameShared()  # live view ticking alongside
            got += mgr.readChunk('RecordingManager')

        assert len(got) == 40
        offsets = [_id(f) for f in got]
        assert offsets == sorted(offsets) and len(set(offsets)) == 40
    finally:
        mgr.finalize()


def test_reader_starting_after_idle_flood_sees_only_fresh_frames():
    mgr = _manager()
    try:
        mgr.startAcquisition()
        mgr._camera.simulate_hardware_trigger(20)
        stale = _id(mgr.getLatestFrame())

        mgr.startChunkConsumer('RecordingManager')
        assert mgr.readChunk('RecordingManager') == []
        assert mgr.chunkBoundaryExcluded('RecordingManager') == 0

        mgr._camera.simulate_hardware_trigger(3)
        frames = mgr.readChunk('RecordingManager')
        assert len(frames) == 3
        assert stale not in [_id(f) for f in frames]
    finally:
        mgr.finalize()


def test_auto_registering_readchunk_also_starts_retaining():
    mgr = _manager()
    try:
        mgr.startAcquisition()
        assert mgr.readChunk('BeadRec') == []
        mgr._camera.simulate_hardware_trigger(4)
        assert len(mgr.readChunk('BeadRec')) == 4
    finally:
        mgr.finalize()


def test_releasing_the_last_consumer_returns_to_newest_only():
    mgr = _manager()
    try:
        mgr.startAcquisition()
        mgr.startChunkConsumer('a')
        mgr.startChunkConsumer('b')
        mgr._camera.simulate_hardware_trigger(5)
        assert mgr._camera.queued_frame_count == 5

        mgr.releaseChunkConsumer('a')
        mgr._camera.simulate_hardware_trigger(5)
        assert mgr._camera.queued_frame_count == 10, 'b still needs every frame'

        mgr.releaseChunkConsumer('b')
        assert mgr._camera.queued_frame_count == 0
        mgr._camera.simulate_hardware_trigger(50)
        assert mgr._camera.queued_frame_count == 1
    finally:
        mgr.finalize()


def test_reconnect_keeps_the_retention_mode():
    mgr = _manager()
    try:
        mgr.startChunkConsumer('RecordingManager')
        mgr._reconnectCameraBackend()
        mgr.startAcquisition()
        mgr._camera.simulate_hardware_trigger(3)
        assert mgr._camera.queued_frame_count == 3
        mgr.releaseChunkConsumer('RecordingManager')
        mgr._reconnectCameraBackend()
        mgr.startAcquisition()
        mgr._camera.simulate_hardware_trigger(3)
        assert mgr._camera.queued_frame_count == 1
    finally:
        mgr.finalize()


# --- Stream-thread callback ----------------------------------------------------


class _Buffer:
    copies = 0

    def __init__(self, value):
        self.value = value
        self.released = False

    def numpy_copy(self):
        type(self).copies += 1
        return np.full((2, 2, 1), self.value, dtype=np.uint8)

    def release(self):
        self.released = True


class _Sink:
    def __init__(self, buffers):
        self._buffers = list(buffers)

    def try_pop_output_buffer(self):
        return self._buffers.pop(0) if self._buffers else None


def _deliver(retaining, n=6):
    _Buffer.copies = 0
    q = FrameQueue(maxlen=16, retaining=retaining)
    buffers = [_Buffer(i) for i in range(n)]
    _QueueListener(q).frames_queued(_Sink(buffers))
    return q, buffers


def test_callback_copies_only_the_newest_of_a_burst_when_idle():
    q, buffers = _deliver(retaining=False)

    assert _Buffer.copies == 1
    assert all(b.released for b in buffers)
    assert q.latest().shape == (2, 2) and q.latest()[0, 0] == 5


def test_callback_copies_every_frame_when_a_reader_needs_them():
    q, buffers = _deliver(retaining=True)

    assert _Buffer.copies == 6
    assert all(b.released for b in buffers)
    assert [f[0, 0] for f in q.drain()] == [0, 1, 2, 3, 4, 5]
