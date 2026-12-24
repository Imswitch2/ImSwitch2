"""A scanner's position feedback (``positionFeedback`` in the setup): the
analog detector reads the feedback channels in its own task, on its clock,
and bins each window at its measured mean position. Simulated only: the
simulated feedback is the command, a ``simulatedLagUs`` later; no NI card
has read a galvo here."""
import copy
import importlib
import json
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcontrol.model import SetupInfo
from imswitch.imcontrol.model.managers.detectors._read_ahead import ReadAhead
from imswitch.imcontrol.model.managers.scan_engines.NidaqScanEngine import NidaqScanEngine
from imswitch.imcontrol.model.scan_program import presets
from imswitch.imcontrol.model.scan_program.engine import setup_channels
from imswitch.imcontrol.model.scan_program.scan_info import TRAJECTORY_KEY
from imswitch.imcontrol.model.scan_program.trajectory import Grid, path_positions

from .test_scan_controller_expert import ExpertRig, _setup_dict

FEEDBACK = {'channel': 'Dev1/ai2', 'umPerVolt': 2.0, 'offsetUm': 0.5,
            'minVolt': -10.0, 'maxVolt': 10.0}
LAG_US = 60.0


def _spiral(lasers, **changes):
    params = dict(x_device='X', y_device='Y', center_um=[0.0, 0.0], radius_um=8.0, turns=8,
                  speed='angular', duration_s=0.1, window_s=2e-5, approach_s=5e-3,
                  pixel_um=0.5, laser=lasers[1])
    params.update(changes)
    return presets.make('trajectory-spiral', params)


def _with_feedback(setup, devices=('X',), **changes):
    setup = copy.deepcopy(setup)
    for device in devices:
        setup['positioners'][device]['managerProperties']['positionFeedback'] = {
            **FEEDBACK, **changes}
    return setup


# -- the engine: what the detectors are told -----------------------------------

def _engine(setup):
    info = SetupInfo.from_json(json.dumps(setup), infer_missing=True)
    return NidaqScanEngine(None, nidaqManager=None, setupInfo=info), info


def test_the_engine_tells_the_detectors_which_scanners_are_read_back():
    setup = _with_feedback(_setup_dict(), simulatedLagUs=LAG_US)
    engine, info = _engine(setup)
    program = _spiral(list(setup['lasers']))
    compiled = engine.compile(program, setup_channels(info), captured_um={'X': 0, 'Y': 0})
    feedback = compiled.scanInfoDict[TRAJECTORY_KEY]['feedback']
    factor = setup['positioners']['X']['managerProperties']['conversionFactor']
    assert feedback == [{'device': 'X', 'column': 0, 'channel': 'Dev1/ai2', 'um_per_volt': 2.0,
                         'offset_um': 0.5, 'min_volt': -10.0, 'max_volt': 10.0,
                         'command_um_per_volt': float(factor),
                         'simulated_lag_s': pytest.approx(LAG_US * 1e-6),
                         'command_card': 'Dev1'}]
    plain, plain_info = _engine(_setup_dict())
    compiled = plain.compile(program, setup_channels(plain_info), captured_um={'X': 0, 'Y': 0})
    assert 'feedback' not in compiled.scanInfoDict[TRAJECTORY_KEY]


@pytest.mark.parametrize('spec, message', [
    ({'umPerVolt': 2.0}, 'needs a channel'),
    ({'channel': 'Dev1/ai2', 'umPerVolt': 0}, 'finite non-zero'),
    ({'channel': 'Dev1/ai2', 'umPerVolt': 'two'}, 'are numbers'),
    ({'channel': 'Dev1/ai2', 'umPerVolt': 2, 'minVolt': 5, 'maxVolt': -5}, 'minVolt below maxVolt'),
    ({'channel': 'Dev1/ai2', 'umPerVolt': 2, 'simulatedLagUs': -1}, '0 or more'),
])
def test_a_malformed_feedback_is_refused_before_anything_runs(spec, message):
    setup = copy.deepcopy(_setup_dict())
    setup['positioners']['X']['managerProperties']['positionFeedback'] = spec
    engine, info = _engine(setup)
    with pytest.raises(Exception) as refused:
        engine.compile(_spiral(list(setup['lasers'])), setup_channels(info),
                       captured_um={'X': 0, 'Y': 0})
    assert message in str(getattr(refused.value, 'report', refused.value)) or \
        message in str(refused.value)


# -- the NI-DAQ task and the read buffer -----------------------------------------

def test_one_input_task_reads_the_detector_and_the_feedback_each_in_its_range(monkeypatch):
    module = importlib.import_module('imswitch.imcontrol.model.managers.NidaqManager')
    from .test_scan_clock_configurable import _manager
    added = []

    class _AITask:
        def __init__(self, name):
            self.ai_channels = SimpleNamespace(
                add_ai_voltage_chan=lambda channel, **k: added.append((channel, k)))
            self.timing = SimpleNamespace(cfg_samp_clk_timing=lambda **k: None,
                                          samp_clk_max_rate=2e6, samp_clk_rate=1e5)
            self.triggers = SimpleNamespace(
                start_trigger=SimpleNamespace(cfg_dig_edge_start_trig=lambda source: None))

        def close(self):
            pass

    monkeypatch.setattr(module, 'nidaqmx', SimpleNamespace(Task=_AITask,
                                                           constants=module.nidaqmx.constants))
    manager = _manager(100_000)
    manager._NidaqManager__simulating = False
    manager._NidaqManager__createChanAITask(
        'PMT', [('Dev1/ai0', -1.0, 1.0), ('Dev1/ai2', -10.0, 10.0)], 'finite',
        '/Dev1/Ctr2InternalOutput', 1e5, -1.0, 1.0, 100, True, 'ao/StartTrigger')
    assert added == [('Dev1/ai0', {'min_val': -1.0, 'max_val': 1.0}),
                     ('Dev1/ai2', {'min_val': -10.0, 'max_val': 10.0})]
    with pytest.raises(Exception, match='a voltage range for each'):
        manager._NidaqManager__createChanAITask(
            'PMT', [('Dev1/ai0', None, 1.0)], 'finite', '/Dev1/Ctr2InternalOutput', 1e5,
            -1.0, 1.0, 100, True, 'ao/StartTrigger')


def test_the_read_buffer_counts_samples_not_values_of_a_multi_channel_read():
    data = np.arange(30.0).reshape(10, 3)                  # 10 samples of 3 channels
    served = iter([data[:4], data[4:]])
    reader = ReadAhead(lambda count, kind: next(served), total=10, chunk=4)
    first = reader.take(3)
    second = reader.take(7)
    assert first.shape == (3, 3) and second.shape == (7, 3)
    assert np.array_equal(np.vstack([first, second]), data) and reader.fetched == 10
    one = ReadAhead(lambda count, kind: 5.0, total=None, chunk=0)   # a scalar read
    assert one.take(1).tolist() == [5.0]


# -- the PMT on the simulated rig -------------------------------------------------

def _pmt_rig(setup):
    setup['detectors']['PMT'] = {
        'managerName': 'PMTManager', 'analogChannel': None, 'digitalLine': None,
        'forAcquisition': True,
        'managerProperties': {'analogInputLine': 'Dev1/ai0', 'mockVoltageMean': 1.0,
                              'mockVoltageNoiseStd': 0.0, 'mockRandomSeed': 3}}
    return ExpertRig(setup)


def _measured(rig, program):
    rig.scan.setProgram(program)
    assert rig.run()
    pmt = rig.master.detectorsManager['PMT']
    return pmt, pmt._trajectoryState['measurement']


@pytest.mark.parametrize('lag_us', [0.0, LAG_US])
def test_the_pmt_bins_each_window_at_its_measured_position(qtbot, lag_us):
    rig = _pmt_rig(_with_feedback(_setup_dict(), devices=('X', 'Y'), simulatedLagUs=lag_us))
    try:
        program = _spiral(rig.lasers)
        pmt, measurement = _measured(rig, program)
        info = rig.scan._compile().scanInfoDict[TRAJECTORY_KEY]
        rate = float(info['rate_hz'])
        t = ((np.asarray(info['window_start']) - rig.scan._scheduleOf(rig.scan._compile())
              .approach_ticks + np.asarray(info['window_ticks']) / 2) / rate)
        beam = path_positions(program.trajectory, np.clip(t - lag_us * 1e-6, 0, None)).T
        read = np.isfinite(measurement.measured_um).all(axis=1)
        assert read.mean() > 0.99
        # a window's measured mean is the beam's mean over the window: within
        # the distance it travels in one window of the beam at its centre
        step = np.max(np.abs(np.diff(beam, axis=0)), axis=0)
        error = np.abs(measurement.measured_um[read] - beam[read]).max(axis=0)
        assert np.all(error <= step + 1e-9), (error, step)
        grid = Grid(tuple(info['grid']['devices']), tuple(info['grid']['first_um']),
                    float(info['grid']['pixel_um']), tuple(info['grid']['shape']))
        covered = pmt._trajectoryState['coverage'] > 0
        expected = np.zeros(grid.shape[::-1], bool).ravel()
        bins = grid.bins_within(measurement.measured_um[read])
        expected[bins[bins >= 0]] = True
        assert np.array_equal(covered.ravel(), expected)
        provenance = pmt._trajectoryState['provenance']
        assert provenance['positions']['measured'] == ['X', 'Y']
        assert provenance['positions']['um_per_volt'] == {'X': 2.0, 'Y': 2.0}
        image = np.squeeze(np.array(pmt._image, float))
        assert np.nanmean(image) == pytest.approx(1.0, abs=1e-3)   # the detector column
    finally:
        rig.close()


def test_without_feedback_the_pmt_reads_one_channel_as_before(qtbot):
    rig = _pmt_rig(_setup_dict())
    try:
        pmt, measurement = _measured(rig, _spiral(rig.lasers))
        assert measurement.measured_um is None
        assert 'positions' not in pmt._trajectoryState['provenance']
    finally:
        rig.close()


def test_a_recording_keeps_every_windows_measured_position_per_frame(qtbot, tmp_path):
    import h5py

    from imswitch.imcontrol.model import RecMode, SaveFormat, SaveMode

    from .test_scan_controller_expert import _wait_for
    rig = _pmt_rig(_with_feedback(_setup_dict(), devices=('X',), simulatedLagUs=LAG_US))
    try:
        rig.scan.setProgram(_spiral(rig.lasers, record_measurements=True))
        recording = rig.master.recordingManager
        recording.startRecording(
            detectorNames=['PMT'], recMode=RecMode.ScanOnce, savename=str(tmp_path / 'fb'),
            saveMode=SaveMode.Disk, saveFormat=SaveFormat.HDF5, attrs={'PMT': {}},
            recFrames=rig.scan.getNumScanPositions(), numCamTTL=rig.scan.getNumCamTTL(),
            stallTimeout=2.0, acquisitionLayouts=rig.scan.getAcquisitionLayouts(['PMT']))
        assert recording.waitForAcquisitionStarted(2.0)
        try:
            assert rig.run()
            _wait_for(lambda: not recording.record, timeout=10.0)
        finally:
            recording.endRecording(emitSignal=False, wait=True)
        measurement = rig.master.detectorsManager['PMT']._trajectoryState['measurement']
        with h5py.File(next(tmp_path.rglob('*.hdf5')), 'r') as f:
            group = f['PMT']
            measured = np.asarray(group['measured_centre_um'][...])
            commanded = np.asarray(group['measurement_centre_um'][...])
            reduction = json.loads(group['data'].attrs['measurement:reduction'])
        assert measured.shape == (1,) + measurement.measured_um.shape
        assert np.allclose(measured[0], measurement.measured_um, equal_nan=True)
        # Y is not read back: its column is the command; X lags it
        assert np.allclose(measured[0][:, 1], commanded[:, 1])
        assert not np.allclose(measured[0][:, 0], commanded[:, 0])
        assert reduction['positions']['measured'] == ['X']
    finally:
        rig.close()


def test_a_counter_claims_no_feedback_it_did_not_read():
    from imswitch.imcontrol.model.managers.detectors._trajectory_measure import (
        TrajectoryMeasurement,
    )
    setup = _with_feedback(_setup_dict(), devices=('X', 'Y'))
    engine, info = _engine(setup)
    compiled = engine.compile(_spiral(list(setup['lasers'])), setup_channels(info),
                              captured_um={'X': 0, 'Y': 0})
    counter = TrajectoryMeasurement(compiled.scanInfoDict, 1, 'counts')
    assert counter.feedback == [] and counter.measured_um is None
    assert 'positions' not in counter.provenance
    analog = TrajectoryMeasurement(compiled.scanInfoDict, 1, 'mean', reads_feedback=True)
    assert [f['device'] for f in analog.feedback] == ['X', 'Y']
