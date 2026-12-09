"""An input task's samples are read straight into an array.

``task.read`` returns a Python list (one float object per sample) and the
detectors made an array of it again; both conversions hold the interpreter,
which kept the GUI thread from running during scans (rig, 2026-12-08).
"""
import sys
import types

import numpy as np
import pytest

from imswitch.imcontrol.model.managers.NidaqManager import NidaqManager


class _Reader:
    calls = []

    def __init__(self, stream):
        self.stream = stream

    def _fill(self, data, number_of_samples_per_channel, timeout):
        _Reader.calls.append((type(self).__name__, data.shape,
                              number_of_samples_per_channel, timeout))
        data[...] = np.arange(data.size, dtype=float).reshape(data.shape)
        return number_of_samples_per_channel

    read_many_sample = _fill
    read_many_sample_double = _fill


class CounterReader(_Reader):
    pass


class AnalogSingleChannelReader(_Reader):
    pass


class AnalogMultiChannelReader(_Reader):
    pass


class _Task:
    in_stream = object()

    def __init__(self, channels=1):
        self.number_of_channels = channels

    def read(self, samples, timeout):
        return [0.0] * samples


class _Manager:
    _readIntoArray = NidaqManager._readIntoArray
    readInputTask = NidaqManager.readInputTask
    _readTimeoutFor = staticmethod(lambda task, samples: 10.0)

    def __init__(self, kinds, tasks):
        self._inputTaskKinds = kinds
        self.tasks = tasks
        self._taskGenerations = {}


@pytest.fixture
def readers(monkeypatch):
    module = types.ModuleType('nidaqmx')
    module.stream_readers = types.SimpleNamespace(
        CounterReader=CounterReader,
        AnalogSingleChannelReader=AnalogSingleChannelReader,
        AnalogMultiChannelReader=AnalogMultiChannelReader)
    monkeypatch.setitem(sys.modules, 'nidaqmx', module)
    _Reader.calls = []
    return _Reader.calls


def test_counter_and_analog_reads_fill_an_array_in_the_driver_call(readers):
    manager = _Manager({'APD': 'ci', 'PMT': 'ai', 'Two': 'ai'},
                       {'APD': _Task(), 'PMT': _Task(), 'Two': _Task(2)})
    apd = manager.readInputTask('APD', 5, timeout=3.0)
    pmt = manager.readInputTask('PMT', 4)
    two = manager.readInputTask('Two', 3)
    assert isinstance(apd, np.ndarray) and apd.dtype == np.float64
    assert apd.tolist() == [0, 1, 2, 3, 4] and pmt.shape == (4,) and two.shape == (2, 3)
    assert readers == [('CounterReader', (5,), 5, 3.0),
                       ('AnalogSingleChannelReader', (4,), 4, 10.0),
                       ('AnalogMultiChannelReader', (2, 3), 3, 10.0)]


def test_a_task_the_readers_cannot_serve_is_read_as_before(readers, monkeypatch):
    manager = _Manager({}, {'Other': _Task()})
    assert manager.readInputTask('Other', 3) == [0.0, 0.0, 0.0]      # kind not recorded
    manager = _Manager({'APD': 'ci'}, {'APD': _Task()})
    monkeypatch.setitem(sys.modules, 'nidaqmx', types.ModuleType('nidaqmx'))
    assert manager.readInputTask('APD', 2) == [0.0, 0.0]             # no stream readers
    assert readers == []


def test_a_driver_error_in_the_read_is_raised(readers, monkeypatch):
    def fail(self, data, number_of_samples_per_channel, timeout):
        raise RuntimeError('samples not available')
    monkeypatch.setattr(CounterReader, 'read_many_sample_double', fail)
    manager = _Manager({'APD': 'ci'}, {'APD': _Task()})
    with pytest.raises(RuntimeError, match='samples not available'):
        manager.readInputTask('APD', 2)
