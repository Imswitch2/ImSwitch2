"""A counter (APD) bins each trajectory window at the scanner's read-back
position: one analog-input task per scan, on the scanners' card, clocked by
its analog output, shared by the scan's counters (``_position_feedback``).
Simulated only: no NI card has read a galvo here; the simulated scanner lags
its command by ``simulatedLagUs`` and its feedback says so."""
import copy
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcontrol.model.managers.detectors import _position_feedback as pf
from imswitch.imcontrol.model.managers.detectors.APDManager import TrajectoryScanWorker
from imswitch.imcontrol.model.scan_program.engine import setup_channels
from imswitch.imcontrol.model.scan_program.scan_info import TRAJECTORY_KEY
from imswitch.imcontrol.model.scan_program.trajectory import Grid, GridAccumulator, path_positions

from .test_scan_controller_expert import ExpertRig, _setup_dict
from .test_trajectory_position_feedback import _engine, _spiral, _with_feedback

LAG_US = 200.0          # 20 waveform samples at 100 kHz: about 0.8 µm at the spiral's edge
ENTRY = {'device': 'X', 'column': 0, 'channel': 'Dev1/ai2', 'um_per_volt': 2.0,
         'offset_um': 0.5, 'min_volt': -10.0, 'max_volt': 10.0,
         'command_um_per_volt': 5.0, 'simulated_lag_s': 0.0}


# -- the shared windows ------------------------------------------------------------

def _readings(n, channels=1):
    return np.arange(n * channels, dtype=float).reshape(n, channels)


def _trapezoid(volts, start, ticks, total):
    """A window's position over it, from the readings at its updates."""
    out = []
    for s, t in zip(start, ticks):
        if t <= 0:
            out.append(np.full(volts.shape[1], np.nan))
            continue
        hi = min(s + t, total - 1)
        x = np.arange(s, hi + 1)
        out.append(np.trapezoid(volts[s:hi + 1], x, axis=0) / (hi - s) if hi > s else volts[s])
    return np.array(out)


def test_each_windows_position_is_its_trapezoid_mean_fetched_once():
    entries = [dict(ENTRY), dict(ENTRY, device='Y', column=1, um_per_volt=3.0, offset_um=-1.0)]
    volts = np.random.default_rng(1).normal(size=(60, 2))
    calls = []

    def fetch(start, count):
        calls.append((start, count))
        return volts[start:start + count]

    start, ticks = [5, 7, 20, 40, 41, 50], [2, 3, 10, 5, 9, 10]   # gaps, an overlap, the end
    windows = pf.FeedbackWindows(entries, start, ticks, fetch, total=60)
    first = windows.means(slice(0, 2))
    rest = windows.means(slice(2, 6))
    again = windows.means(slice(0, 6))
    expected = _trapezoid(volts, start, ticks, 60) * [2.0, 3.0] + [0.5, -1.0]
    assert np.allclose(np.vstack([first, rest]), expected) and np.allclose(again, expected)
    # read as far as asked (the reading after a window too), each reading
    # once, and nothing kept once no window needs it
    assert calls == [(0, 11), (11, 49)]
    assert windows._bufferStart == 60 and len(windows._buffer) == 0 and windows.complete


def test_on_a_moving_scanner_the_trapezoid_is_the_mean_position_not_half_a_sample_early():
    # readings at the updates of a scanner moving 1 µm per waveform sample
    windows = pf.FeedbackWindows([dict(ENTRY, um_per_volt=1.0, offset_um=0.0)], [10], [4],
                                 lambda s, c: _readings(100)[s:s + c], total=100)
    assert windows.means(slice(0, 1))[0, 0] == pytest.approx(12.0)     # over 10..14


def test_a_window_of_no_samples_has_no_position_and_windows_must_be_in_order():
    windows = pf.FeedbackWindows([ENTRY], [0, 3], [2, 0], lambda s, c: _readings(10)[s:s + c],
                                 total=10)
    means = windows.means(slice(0, 2))
    assert np.isfinite(means[0]).all() and np.isnan(means[1]).all()
    with pytest.raises(ValueError, match='time order'):
        pf.FeedbackWindows([ENTRY], [5, 3], [1, 1], None)


def test_detectors_on_several_threads_get_the_same_windows_and_one_read_each():
    volts = _readings(2000)
    fetched = []

    def fetch(start, count):
        fetched.append(count)
        return volts[start:start + count]

    start = np.arange(0, 2000, 10)
    windows = pf.FeedbackWindows([ENTRY], start, np.full(len(start), 10), fetch, total=2000)
    results = {}

    def reader(name):
        out = []
        for first in range(0, len(start), 7):
            out.append(windows.means(slice(first, first + 7)))
        results[name] = np.vstack(out)

    threads = [threading.Thread(target=reader, args=(n,)) for n in ('APD', 'APD 2')]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert np.array_equal(results['APD'], results['APD 2'])
    assert sum(fetched) == 2000


def _share(n=30, closes=None):
    windows = pf.FeedbackWindows([ENTRY], [0, 10, 20], [5, 5, 5],
                                 lambda s, c: _readings(n)[s:s + c], total=n)
    return pf.SharedFeedback(windows, lambda: (closes if closes is not None else []).append(1))


def test_one_apd_stopped_alone_leaves_the_others_reading():
    closes = []
    share = _share(closes=closes)
    first, second = object(), object()
    share.hold(first)
    share.hold(second)
    share.windows.means(slice(0, 1))
    share.release(first)                       # stopped early: the other reads on
    assert not closes and not share.windows.closed
    assert np.isfinite(share.windows.means(slice(1, 3))).all()
    share.release(second)
    share.release(second)                      # a teardown retried: closed once
    assert closes == [1] and share.windows.closed


def test_the_task_closes_once_every_window_is_worked_out_and_keeps_what_it_has():
    closes = []
    share = _share(closes=closes)
    share.hold('APD')
    share.hold('APD 2')
    known = share.windows.means(slice(0, 3))
    share.release('APD')                       # finished: every window is known
    assert closes == [1]
    assert np.allclose(share.windows.means(slice(0, 3)), known)
    early = _share()
    early.hold('APD')
    early.windows.means(slice(0, 1))
    early.release('APD')
    with pytest.raises(RuntimeError, match='closed before'):
        early.windows.means(slice(1, 2))


def test_a_failed_close_is_tried_again_at_the_next_release():
    attempts = []

    def close():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError('driver')

    share = pf.SharedFeedback(_share().windows, close)
    share.hold('APD')
    with pytest.raises(RuntimeError, match='driver'):
        share.release('APD')
    assert not share.windows.closed
    share.release('APD')
    assert attempts == [1, 1] and share.windows.closed


def test_the_scan_shares_one_feedback_and_a_closed_one_is_not_handed_out():
    owner = SimpleNamespace()
    key, made = {'trajectory': 1}, []

    def make():
        made.append(1)
        return _share()

    first = pf.shared_feedback(owner, key, 'APD', make)
    second = pf.shared_feedback(owner, key, 'APD 2', make)
    assert first is second and first.users == 2 and len(made) == 1
    other = pf.shared_feedback(owner, {'trajectory': 1}, 'APD', make)       # another scan
    assert other is not first
    first.release('APD')
    first.release('APD 2')
    assert pf.shared_feedback(owner, key, 'APD', make) is not first


# -- who may read it -------------------------------------------------------------

def test_counters_read_the_feedback_unless_an_analog_detector_does_or_the_cards_differ():
    feedback = [dict(ENTRY, command_card='Dev1'),
                dict(ENTRY, device='Y', channel='Dev1/ai3', command_card='Dev1')]
    assert pf.counter_feedback_plan(feedback, {}) == (True, None)
    # a PMT reads every feedback channel in its own task, whatever its card
    for card in ('Dev1', 'Dev2'):
        reads, reason = pf.counter_feedback_plan(feedback, {'PMT': card})
        assert not reads and 'PMT' in reason and 'its own analog-input task' in reason
    reads, reason = pf.counter_feedback_plan([ENTRY, dict(ENTRY, channel='Dev2/ai0')], {})
    assert not reads and 'one card' in reason
    reads, reason = pf.counter_feedback_plan([dict(ENTRY, command_card='Dev2')], {})
    assert not reads and 'on Dev1 and the command on Dev2' in reason
    assert pf.counter_feedback_plan([dict(ENTRY, command_card=None)], {}) == (True, None)
    assert pf.card_of(0) == 'Dev1' and pf.card_of('/Dev3/ai1') == 'Dev3' and pf.card_of('') is None


def test_the_nidaq_manager_names_the_analog_detectors_taking_part_and_their_cards():
    from .test_scan_clock_configurable import _manager
    manager = _manager(100_000)
    manager._NidaqManager__setupInfo = SimpleNamespace(detectors={
        'PMT': SimpleNamespace(managerProperties={'analogInputLine': 'Dev1/ai0'}),
        'PMT B': SimpleNamespace(managerProperties={'analogInputLine': '/Dev2/ai0'}),
        'APD': SimpleNamespace(managerProperties={'ctrInputLine': 'Dev1/ctr0'})})
    assert manager.analogInputCardsOf(None) == {'PMT': 'Dev1', 'PMT B': 'Dev2'}
    assert manager.analogInputCardsOf(['APD', 'PMT B']) == {'PMT B': 'Dev2'}


def test_an_integer_analog_input_line_is_on_the_detectors_own_card():
    # PMTManager reads analogInputLine 0 as "<deviceName or Dev1>/ai0": the
    # counters must see that card as taken, or they open a second AI task on it
    from .test_scan_clock_configurable import _manager
    manager = _manager(100_000)
    manager._NidaqManager__setupInfo = SimpleNamespace(detectors={
        'PMT': SimpleNamespace(managerProperties={'analogInputLine': 0}),
        'PMT B': SimpleNamespace(managerProperties={'analogInputLine': 1, 'deviceName': 'Dev2'})})
    assert manager.analogInputCardsOf(None) == {'PMT': 'Dev1', 'PMT B': 'Dev2'}


@pytest.mark.parametrize('channel, card', [('Dev1/ao0', 'Dev1'), ('/Dev2/ao0', 'Dev2'), (0, 'Dev1')])
def test_the_engine_says_which_card_plays_each_read_back_scanners_command(channel, card):
    setup = _with_feedback(_setup_dict(), channel='Dev2/ai2')
    setup['positioners']['X']['analogChannel'] = channel
    engine, info = _engine(setup)
    compiled = engine.compile(_spiral(list(setup['lasers'])), setup_channels(info),
                              captured_um={'X': 0, 'Y': 0})
    assert compiled.scanInfoDict[TRAJECTORY_KEY]['feedback'][0]['command_card'] == card


def test_the_simulated_beam_lags_its_command_by_the_feedback_lag():
    signals = {'scanSignalsDict': {'X': np.arange(10.0), 'Y': np.arange(10.0)}, 'other': 1}
    moved = pf.lagged_signals(signals, [dict(ENTRY, simulated_lag_s=3e-5)], 1e5)
    assert moved['scanSignalsDict']['X'].tolist() == [0, 0, 0, 0, 1, 2, 3, 4, 5, 6]
    assert moved['scanSignalsDict']['Y'].tolist() == list(range(10)) and moved['other'] == 1
    assert pf.lagged_signals(signals, [ENTRY], 1e5) is signals


# -- the task on a card (no card here: a recording stand-in) ------------------------

def test_on_a_card_the_feedback_is_one_task_on_the_analog_output_clock(monkeypatch):
    import importlib
    module = importlib.import_module('imswitch.imcontrol.model.managers.NidaqManager')
    from .test_scan_clock_configurable import _manager
    timing, added, triggers = {}, [], []

    class _AITask:
        def __init__(self, name):
            self.ai_channels = SimpleNamespace(
                add_ai_voltage_chan=lambda channel, **k: added.append((channel, k)))
            self.timing = SimpleNamespace(cfg_samp_clk_timing=lambda **k: timing.update(k),
                                          samp_clk_max_rate=1e6, samp_clk_rate=1e5)
            self.triggers = SimpleNamespace(
                start_trigger=SimpleNamespace(cfg_dig_edge_start_trig=triggers.append))

    monkeypatch.setattr(module, 'nidaqmx', SimpleNamespace(Task=_AITask,
                                                           constants=module.nidaqmx.constants))
    real = _manager(100_000)
    real._NidaqManager__simulating = False
    volts = np.vstack([np.linspace(0, 1, 40), np.linspace(1, 2, 40)])    # (channels, readings)
    calls = []

    class _Nidaq:
        def startInputTask(self, name, kind, *args):
            calls.append(('start', name, kind))
            real._NidaqManager__createChanAITask(name, *args)
            return 7

        def readInputTask(self, name, count, generation=None):
            calls.append(('read', name, count, generation))
            done = sum(c[2] for c in calls if c[0] == 'read') - count
            data = volts[:, done:done + count]
            return data[0] if len(data) == 1 else data      # one channel: one row

        def inputTaskDone(self, name, generation=None, completeScan=True):
            calls.append(('done', name, generation, completeScan))

    feedback = [ENTRY, dict(ENTRY, device='Y', column=1, channel='Dev1/ai3', um_per_volt=1.0,
                            offset_um=0.0)]
    info = {TRAJECTORY_KEY: {'feedback': feedback, 'rate_hz': 1e5,
                             'window_start': [0, 20], 'window_ticks': [10, 20]},
            'scan_samples_total': 40}
    worker = SimpleNamespace(_manager=SimpleNamespace(_simulation_mode=False,
                                                      _nidaqManager=_Nidaq()))
    share = TrajectoryScanWorker._makeFeedback(worker, info, {}, feedback)
    share.hold(worker)
    means = share.windows.means(slice(0, 2))
    assert calls[0] == ('start', pf.FEEDBACK_TASK, 'ai')
    assert timing['source'] == '/Dev1/ao/SampleClock' and timing['rate'] == 1e5
    assert timing['samps_per_chan'] == 40 and not triggers
    assert added == [('Dev1/ai2', {'min_val': -10.0, 'max_val': 10.0}),
                     ('Dev1/ai3', {'min_val': -10.0, 'max_val': 10.0})]
    expected = _trapezoid(volts.T, [0, 20], [10, 20], 40)
    assert np.allclose(means, expected * [2.0, 1.0] + [0.5, 0.0])
    share.release(worker)
    share.release(worker)
    assert calls[-1] == ('done', pf.FEEDBACK_TASK, 7, False)
    assert sum(1 for c in calls if c[0] == 'done') == 1
    # one scanner read back: the driver hands one row, made one column
    volts = volts[:1]
    calls.clear()
    single = TrajectoryScanWorker._makeFeedback(worker, info, {}, feedback[:1])
    assert np.allclose(single.windows.means(slice(0, 2))[:, 0],
                       _trapezoid(volts.T, [0, 20], [10, 20], 40)[:, 0] * 2.0 + 0.5)


# -- the APDs on the simulated rig --------------------------------------------------

def _feedback_setup(**changes):
    return _with_feedback(_setup_dict(), devices=('X', 'Y'), simulatedLagUs=LAG_US, **changes)


def _run(rig, program):
    rig.scan.setProgram(program)
    assert rig.run()
    return {name: rig.master.detectorsManager[name]._trajectoryState
            for name in ('APD', 'APD 2')}


def _beam(rig, program, lag_us):
    info = rig.scan._compile().scanInfoDict[TRAJECTORY_KEY]
    rate = float(info['rate_hz'])
    approach = rig.scan._scheduleOf(rig.scan._compile()).approach_ticks
    t = (np.asarray(info['window_start']) - approach
         + np.asarray(info['window_ticks']) / 2) / rate
    return info, path_positions(program.trajectory, np.clip(t - lag_us * 1e-6, 0, None)).T


def _image_at(info, values, seconds, centres):
    """The count-rate image of ``values`` binned at ``centres``."""
    grid = Grid(tuple(info['grid']['devices']), tuple(info['grid']['first_um']),
                float(info['grid']['pixel_um']), tuple(info['grid']['shape']))
    accumulator = GridAccumulator(grid, 'counts')
    bins = np.where(np.asarray(info['bin']) >= 0, grid.bins_within(centres), -1)
    accumulator.add(bins, values, seconds)
    return grid, accumulator.image()


def _truth(rig, grid):
    from imswitch.imcontrol.model.managers.detectors._mock_sample import MockSample
    sample = MockSample.from_property(
        rig.setupDict['detectors']['APD']['managerProperties']['mockSample'])
    xs = grid.first_um[0] + grid.pixel_um * np.arange(grid.shape[0])
    ys = grid.first_um[1] + grid.pixel_um * np.arange(grid.shape[1])
    xx, yy = np.meshgrid(xs, ys)
    return sample.brightness(xx, yy)


def _corr(image, truth):
    image = np.squeeze(np.asarray(image, float))
    ok = np.isfinite(image)
    return float(np.corrcoef(image[ok], truth[ok])[0, 1])


def test_two_apds_bin_each_window_where_the_lagging_scanner_was(qtbot):
    rig = ExpertRig(_feedback_setup())
    try:
        program = _spiral(rig.lasers, record_measurements=True)
        states = _run(rig, program)
        info, beam = _beam(rig, program, LAG_US)
        first = states['APD']['measurement']
        second = states['APD 2']['measurement']
        read = np.isfinite(first.measured_um).all(axis=1)
        assert read.mean() > 0.99
        # one feedback, both counters: the same measured centres
        assert np.array_equal(first.measured_um, second.measured_um, equal_nan=True)
        step = np.max(np.abs(np.diff(beam, axis=0)), axis=0)
        error = np.abs(first.measured_um[read] - beam[read]).max(axis=0)
        assert np.all(error <= step + 1e-9), (error, step)
        provenance = states['APD']['provenance']['positions']
        assert provenance['measured'] == ['X', 'Y'] and 'shared' in provenance['task']
        # the read-back binning images the sample better than the command does
        _, measured = _image_at(info, first.values, first.seconds, first.measured_um)
        grid, commanded = _image_at(info, first.values, first.seconds, first.binned_um)
        truth = _truth(rig, grid)
        live = np.squeeze(np.array(rig.master.detectorsManager['APD']._image, float))
        assert np.allclose(live, np.squeeze(measured), equal_nan=True)
        assert _corr(measured, truth) > _corr(commanded, truth) + 0.1, (
            _corr(measured, truth), _corr(commanded, truth))
        shares = rig.master.nidaqManager.__dict__.get('_positionFeedbackShares', [])
        assert shares and all(share.windows.closed for _, share in shares)
    finally:
        rig.close()


def test_with_an_analog_detector_on_the_card_the_apd_bins_at_the_command_and_says_why(qtbot):
    setup = _feedback_setup()
    setup['detectors']['PMT'] = {
        'managerName': 'PMTManager', 'analogChannel': None, 'digitalLine': None,
        'forAcquisition': True,
        'managerProperties': {'analogInputLine': 'Dev1/ai0', 'mockVoltageMean': 1.0,
                              'mockVoltageNoiseStd': 0.0, 'mockRandomSeed': 3}}
    rig = ExpertRig(setup)
    try:
        program = _spiral(rig.lasers)
        rig.scan.setProgram(program)
        assert rig.run()
        apd = rig.master.detectorsManager['APD']._trajectoryState
        pmt = rig.master.detectorsManager['PMT']._trajectoryState
        assert apd['measurement'].measured_um is None
        positions = apd['provenance']['positions']
        assert positions['measured'] == [] and 'PMT' in positions['how']
        assert pmt['provenance']['positions']['measured'] == ['X', 'Y']
    finally:
        rig.close()


def test_without_feedback_the_apd_bins_at_the_command_as_before(qtbot):
    rig = ExpertRig(copy.deepcopy(_setup_dict()))
    try:
        states = _run(rig, _spiral(rig.lasers))
        assert states['APD']['measurement'].measured_um is None
        assert 'positions' not in states['APD']['provenance']
    finally:
        rig.close()
