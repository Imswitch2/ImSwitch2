"""The free-running mock Hamamatsu after its acquisition is started again.

Found by starting every shipped mock setup for real
(``imswitch/testing/_test/test_every_shipped_setup.py``): on
``etsted_advanced_mock_setup`` a snap taken with the live view off returned
the frame of the snap before it -- dark after the laser was switched on,
lit after it was switched off.
"""
import types

import numpy as np

from imswitch.imcontrol.model.interfaces import hamamatsu_mock
from imswitch.imcontrol.model.interfaces.hamamatsu_mock import MockHamamatsu


class _Source:
    """A free-running frame source whose frames say what the light was."""
    free_running = True

    def __init__(self):
        self.light = 0
        self.taken = 0

    def liveFrame(self, shape, advance=False, exposure_s=None):
        self.taken += bool(advance)
        return np.full(shape, self.light, np.uint16)

    def skip(self, n, shape):
        self.taken += n


def _camera(monkeypatch):
    now_ns = [1_000_000_000_000]
    monkeypatch.setattr(hamamatsu_mock, 'time',
                        types.SimpleNamespace(time_ns=lambda: now_ns[0]))
    camera = MockHamamatsu()
    camera.setPropertyValue('subarray_hsize', 8)
    camera.setPropertyValue('subarray_vsize', 8)
    camera.setPropertyValue('internal_frame_rate', 10)
    camera.setPropertyValue('trigger_source', 1)
    camera.mock_frame_source = _Source()
    return camera, now_ns


def test_the_first_frame_after_a_restart_is_not_the_one_of_the_acquisition_before(monkeypatch):
    camera, now_ns = _camera(monkeypatch)
    source = camera.mock_frame_source
    camera.startAcquisition()
    assert camera.getLast().max() == 0          # the first snap: dark
    camera.stopAcquisition()

    source.light = 500                          # the laser goes on, any time later
    now_ns[0] += 5_000_000_000
    camera.startAcquisition()                   # the next snap starts the camera again ...
    frame = camera.getLast()                    # ... and reads before a frame period is over
    assert frame.max() == 500

    # Within one acquisition nothing changed: the same frame until the next is due.
    assert camera.getLast() is frame
    now_ns[0] += 100_000_000                    # one frame period at 10 frames a second
    assert camera.getLast() is not frame


def test_a_restart_takes_no_frame_the_clock_did_not_make(monkeypatch):
    """The look after a restart shows the sample; it is not a frame taken
    (bleaching, events and blinking move on with frames taken only)."""
    camera, now_ns = _camera(monkeypatch)
    source = camera.mock_frame_source
    camera.startAcquisition()
    camera.getLast()
    camera.stopAcquisition()
    camera.startAcquisition()
    camera.getLast()
    assert source.taken == 0
