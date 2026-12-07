"""The Lifetime panel's "Keep histograms (per-pixel)".

Off (the default) the panel runs and saves exactly as before: the selected
detector alone, ``capture_cube=False``, no cube in the file. On, Run once
and Live run every time-resolved detector in one scan (one product session
each), keep the last valid per-pixel cube of each in RAM within
``memory.keptHistogramsMB`` and Save writes them; unticking or closing frees
them, no session stays armed, a script's session is never touched, and a
scan started from the Scan panel is not covered. The last test drives it on
the shipped two-colour FLIM mock setup.
"""

from __future__ import annotations

import re
import threading
from dataclasses import replace
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from imswitch.imcommon.model import memory_limits
from imswitch.imcommon.model.memory_limits import MIB
from imswitch.imcontrol._test.unit.test_lifetime_controller import (
    NBINS,
    NX,
    NY,
    _Comm,
    _Detectors,
    _FakeDetector,
    _facade_detector,
    _live,
    _products,
)
from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.controller.controllers.LifetimeController import (
    LifetimeController,
    add_cube,
    describe_cube,
)
from imswitch.imcontrol.model.timeresolved import (
    TimeResolvedScanConfig,
    load_products,
    load_run,
)
from imswitch.imcontrol.view.widgets.LifetimeWidget import LifetimeWidget
from imswitch.imcontrol.view.widgets.basewidgets import WidgetFactory

pytestmark = pytest.mark.nohardware

NAMES = ('A', 'B')


def _cube_products(seed=0, tau=2.5, valid=True, scale=1):
    products = _products(seed=seed, tau=tau)
    rng = np.random.default_rng(seed)
    cube = (rng.poisson(5, size=(NY, NX, NBINS)) * scale).astype(np.uint32)
    products.metadata['frame_valid'] = valid
    return replace(products, cube_counts=cube)


class _KeepDetector(_FakeDetector):
    """A fake detector returning a cube only when the session asked for one,
    as the real one does."""

    def __init__(self, seed):
        super().__init__()
        self.seed = seed
        self.frames = []        # queued finals; else a fresh one each scan
        self.wait_error = None

    def waitForFinalTimeResolvedProducts(self, timeout_s=None, owner=None):
        if self.wait_error is not None:
            raise self.wait_error
        config = self.configured[-1][0]
        products = self.frames.pop(0) if self.frames else _cube_products(self.seed)
        if not config.capture_cube:
            products = replace(products, cube_counts=None)
        self.final = products
        return products


class _Scan:
    def __init__(self, detectors):
        self.detectors = detectors
        self.runs = []
        self.armed = []
        self.gate = None

    def run_once(self, timeout_s=None):
        if self.gate is not None:
            self.gate.wait(5.0)
        self.runs.append(timeout_s)
        self.armed.append({name: d.owner for name, d in self.detectors.items()})


@pytest.fixture
def rig(qapp, monkeypatch):
    memory_limits.reset()
    detectors = {name: _KeepDetector(seed) for seed, name in enumerate(NAMES)}
    comm = _Comm()
    master = SimpleNamespace(detectorsManager=_Detectors(detectors), timeTaggerManager=None)
    widget = WidgetFactory(None).createWidget(LifetimeWidget)
    controller = LifetimeController(setupInfo=SimpleNamespace(), commChannel=comm, master=master,
                                    widget=widget, factory=None, moduleCommChannel=None)
    scan = _Scan(detectors)
    built = []

    def build(names):
        built.append(names)
        names = [names] if isinstance(names, str) else list(names)
        facades = {name: _facade_detector(detectors[name]) for name in names}
        return SimpleNamespace(time_resolved_detectors=facades,
                               time_resolved=facades[names[0]], scan=scan)
    monkeypatch.setattr(controller, '_buildFacade', build)
    rig = SimpleNamespace(detectors=detectors, comm=comm, widget=widget, controller=controller,
                          scan=scan, built=built)
    yield rig
    controller.closeEvent()
    memory_limits.reset()


def _run(rig, qtbot):
    rig.widget.runButton.click()
    qtbot.waitUntil(lambda: rig.widget.runButton.isEnabled(), timeout=5000)
    qtbot.waitUntil(lambda: not rig.controller._workerBusy(), timeout=5000)


def _save(rig, qtbot, tmp_path):
    rig.comm.folder = str(tmp_path)
    rig.widget.saveButton.click()
    qtbot.waitUntil(lambda: rig.widget.footerStatus.text().startswith('saved'), timeout=5000)
    return sorted(tmp_path.glob('*.h5'))


def _owners(rig):
    return {name: d.owner for name, d in rig.detectors.items()}


# --------------------------------------------------------------------------- #
# Off: as before                                                               #
# --------------------------------------------------------------------------- #


def test_off_by_default_runs_the_selected_detector_without_a_cube(rig, qtbot, tmp_path):
    widget = rig.widget
    assert not widget.keepHistogramsCheck.isChecked()
    assert 'Scan panel' in widget.keepHistogramsCheck.toolTip()
    _run(rig, qtbot)
    assert rig.built == ['A'], 'the selected detector alone, as before'
    assert rig.detectors['B'].configured == []
    config = rig.detectors['A'].configured[-1][0]
    assert isinstance(config, TimeResolvedScanConfig) and config.capture_cube is False
    assert rig.controller._kept == {} and widget.keptStatusLabel.text() == ''
    files = _save(rig, qtbot, tmp_path)
    assert len(files) == 1 and re.fullmatch(r'lifetime_\d{6}\.h5', files[0].name)
    with h5py.File(files[0], 'r') as f:
        assert 'cube_counts' not in f['time_resolved']
    assert 'histograms' not in widget.footerStatus.text()


# --------------------------------------------------------------------------- #
# On                                                                           #
# --------------------------------------------------------------------------- #


def test_on_keeps_every_detectors_cube_from_one_scan(rig, qtbot):
    widget, controller = rig.widget, rig.controller
    widget.keepHistogramsCheck.setChecked(True)
    assert widget.keptStatusLabel.text() == 'histograms: none kept yet'
    _run(rig, qtbot)
    assert rig.built == [['A', 'B']]
    assert len(rig.scan.runs) == 1, 'one scan for both'
    assert all(owner is not None for owner in rig.scan.armed[0].values()), 'both armed for it'
    for name in NAMES:
        assert rig.detectors[name].configured[-1][0].capture_cube is True
    assert _owners(rig) == {'A': None, 'B': None}, 'no session stays armed'
    assert set(controller._kept) == set(NAMES)
    nbytes = NY * NX * NBINS * 4
    assert widget.keptStatusLabel.text() == (
        f'histograms kept: 2 detectors, {memory_limits.describeBytes(2 * nbytes)}')
    # The shown products carry no cube: it lives in the kept store only.
    assert controller._lastProducts.cube_counts is None
    assert controller._cache['B']['_lastProducts'].cube_counts is None
    # Switching the detector keeps them.
    widget.detectorCombo.setCurrentText('B')
    assert set(controller._kept) == set(NAMES)


def test_the_next_run_replaces_the_cubes_never_a_history(rig, qtbot):
    rig.widget.keepHistogramsCheck.setChecked(True)
    _run(rig, qtbot)
    first = rig.controller._kept['A']['products'].cube_counts
    rig.detectors['A'].frames = [_cube_products(seed=7)]
    _run(rig, qtbot)
    kept = rig.controller._kept
    assert len(kept) == 2
    assert kept['A']['products'].cube_counts is not first
    np.testing.assert_array_equal(kept['A']['products'].cube_counts,
                                  _cube_products(seed=7).cube_counts)


def test_untick_and_close_free_the_cubes(rig, qtbot, qapp, monkeypatch):
    widget, controller = rig.widget, rig.controller
    widget.keepHistogramsCheck.setChecked(True)
    _run(rig, qtbot)
    assert controller._kept
    widget.keepHistogramsCheck.setChecked(False)
    assert controller._kept == {} and widget.keptStatusLabel.text() == ''
    widget.keepHistogramsCheck.setChecked(True)
    _run(rig, qtbot)
    assert controller._kept
    controller.closeEvent()
    assert controller._kept == {}


def test_save_writes_the_selected_detectors_cube_under_the_usual_name(rig, qtbot, tmp_path):
    rig.widget.keepHistogramsCheck.setChecked(True)
    _run(rig, qtbot)
    files = _save(rig, qtbot, tmp_path)
    assert len(files) == 1 and re.fullmatch(r'lifetime_\d{6}\.h5', files[0].name)
    products = load_products(files[0])
    np.testing.assert_array_equal(products.cube_counts,
                                  rig.controller._kept['A']['products'].cube_counts)
    assert products.metadata['run']['detector'] == 'A'
    assert 'with histograms' in rig.widget.footerStatus.text()


def test_save_with_show_all_writes_every_detector_as_one_run(rig, qtbot, tmp_path):
    widget = rig.widget
    widget.keepHistogramsCheck.setChecked(True)
    _run(rig, qtbot)
    widget.showAllCheck.setChecked(True)
    assert widget.isShowAll()
    files = _save(rig, qtbot, tmp_path)
    names = [f.name for f in files]
    assert len(files) == 2, names
    assert re.fullmatch(r'lifetime_A_\d{6}\.h5', names[0]) and \
        re.fullmatch(r'lifetime_B_\d{6}\.h5', names[1])
    loaded = load_run(files[0])
    assert list(loaded) == ['A', 'B']
    run_ids = {p.metadata['run']['run_id'] for p in loaded.values()}
    assert len(run_ids) == 1
    for name in NAMES:
        np.testing.assert_array_equal(loaded[name].cube_counts,
                                      rig.controller._kept[name]['products'].cube_counts)


def test_untick_then_save_is_the_previous_save(rig, qtbot, tmp_path):
    rig.widget.keepHistogramsCheck.setChecked(True)
    _run(rig, qtbot)
    rig.widget.keepHistogramsCheck.setChecked(False)
    files = _save(rig, qtbot, tmp_path)
    with h5py.File(files[0], 'r') as f:
        assert 'cube_counts' not in f['time_resolved']


# --------------------------------------------------------------------------- #
# Memory                                                                       #
# --------------------------------------------------------------------------- #


def test_the_tooltip_says_the_cost_for_the_current_scan(rig, qtbot, monkeypatch):
    rig.comm.getDimsScan = lambda: (64, 64, 0)
    for detector in rig.detectors.values():
        detector.parameters['n_bins'].value = 391
    rig.controller._refreshKeepHint()
    tip = rig.widget.keepHistogramsCheck.toolTip()
    assert '64 × 64 × 391 bins: 6.1 MiB per detector' in tip
    assert '2 detectors 12.2 MiB of the 2048 MiB limit' in tip
    assert 'memory.keptHistogramsMB' in tip
    assert describe_cube((64, 64, 391), 64 * 64 * 391 * 4) == '64 × 64 × 391 bins: 6.1 MiB'


def test_a_run_above_the_limit_is_refused_up_front(rig, qtbot):
    memory_limits.configure(SimpleNamespace(keptHistogramsMB=1))
    rig.comm.getDimsScan = lambda: (128, 128, 0)
    rig.widget.keepHistogramsCheck.setChecked(True)
    rig.widget.runButton.click()
    footer = rig.widget.footerStatus.text()
    assert 'above the 1.0 MiB limit' in footer and 'memory.keptHistogramsMB' in footer
    assert '128 × 128 × 20 bins: 1.2 MiB' in footer
    assert rig.scan.runs == [] and rig.built == []
    assert all(d.configured == [] for d in rig.detectors.values())
    assert 'refused' in rig.widget.keptStatusLabel.text()
    # Unticked, the same run goes ahead as before.
    rig.widget.keepHistogramsCheck.setChecked(False)
    _run(rig, qtbot)
    assert rig.built == ['A']


def test_a_size_only_known_after_the_scan_is_not_kept_above_the_limit(rig, qtbot):
    memory_limits.configure(SimpleNamespace(keptHistogramsMB=1))
    for detector in rig.detectors.values():
        detector.frames = [replace(_cube_products(), cube_counts=np.ones(
            (256, 256, NBINS), np.uint32))]
    rig.widget.keepHistogramsCheck.setChecked(True)
    _run(rig, qtbot)
    assert rig.controller._kept == {}
    assert 'not kept' in rig.widget.keptStatusLabel.text()


def test_accumulate_keeps_one_summed_cube(rig, qtbot):
    rig.widget.keepHistogramsCheck.setChecked(True)
    rig.widget.accumulateSpin.setValue(3)
    _run(rig, qtbot)
    assert len(rig.scan.runs) == 3
    kept = rig.controller._kept['A']['products']
    np.testing.assert_array_equal(kept.cube_counts, 3 * _cube_products(0).cube_counts)
    assert kept.cube_counts.dtype == np.uint32
    assert kept.metadata['frames_accumulated'] == 3


def test_add_cube_never_wraps():
    big = np.full((2, 2, 3), np.iinfo(np.uint32).max - 1, dtype=np.uint32)
    total = add_cube(None, big)
    total = add_cube(total, np.full((2, 2, 3), 5, dtype=np.uint32))
    assert total.dtype == np.uint64
    assert int(total[0, 0, 0]) == np.iinfo(np.uint32).max + 4
    small = add_cube(np.ones((1, 1, 2), np.uint32), np.ones((1, 1, 2), np.uint32))
    assert small.dtype == np.uint32 and small.tolist() == [[[2, 2]]]
    with pytest.raises(ValueError):
        add_cube(np.ones((1, 2, 3), np.uint32), np.ones((2, 2, 3), np.uint32))


def test_the_memory_setting_is_a_named_limit():
    from imswitch.imcontrol.model.Options import MemoryOptions
    assert MemoryOptions().keptHistogramsMB == 2048
    assert memory_limits.settingRef('keptHistogramsBytes') == \
        'memory.keptHistogramsMB in imcontrol_options.json'
    memory_limits.configure(SimpleNamespace(keptHistogramsMB=300))
    try:
        assert memory_limits.effectiveBytes('keptHistogramsBytes', 1) == 300 * MIB
        assert LifetimeController._keepLimitBytes() == 300 * MIB
    finally:
        memory_limits.reset()
    assert LifetimeController._keepLimitBytes() == 2048 * MIB


# --------------------------------------------------------------------------- #
# Live, stop, errors, other owners                                             #
# --------------------------------------------------------------------------- #


def test_live_keeps_the_last_valid_scan(rig, qtbot):
    widget, controller = rig.widget, rig.controller
    widget.keepHistogramsCheck.setChecked(True)
    good = _cube_products(seed=3)
    bad = _cube_products(seed=4, valid=False)
    detector = rig.detectors['A']
    detector.frames = [_cube_products(seed=2), good, bad]
    original = detector.waitForFinalTimeResolvedProducts

    def wait(timeout_s=None, owner=None):
        products = original(timeout_s, owner)
        if not detector.frames:
            controller._stopEvent.set()   # Stop after this (the third) scan
        return products
    detector.waitForFinalTimeResolvedProducts = wait
    widget.liveButton.setChecked(True)
    qtbot.waitUntil(lambda: widget.runButton.isEnabled(), timeout=5000)
    qtbot.waitUntil(lambda: not controller._workerBusy(), timeout=5000)
    assert len(rig.scan.runs) == 3
    kept = controller._kept['A']
    np.testing.assert_array_equal(kept['products'].cube_counts, good.cube_counts)
    assert kept['valid'] and 'frame invalid' in widget.keptStatusLabel.text()
    assert len(controller._kept) == 2
    assert _owners(rig) == {'A': None, 'B': None}


def test_stop_leaves_no_session_armed(rig, qtbot):
    widget, controller, comm = rig.widget, rig.controller, rig.comm
    widget.keepHistogramsCheck.setChecked(True)
    rig.scan.gate = threading.Event()
    widget.liveButton.setChecked(True)
    qtbot.waitUntil(lambda: all(d.owner for d in rig.detectors.values()), timeout=2000)
    widget.stopButton.click()
    assert comm.aborts == 1
    rig.scan.gate.set()
    qtbot.waitUntil(lambda: widget.runButton.isEnabled(), timeout=5000)
    qtbot.waitUntil(lambda: not controller._workerBusy(), timeout=5000)
    assert _owners(rig) == {'A': None, 'B': None}


def test_an_error_leaves_no_session_armed_and_keeps_the_previous_cubes(rig, qtbot):
    widget, controller = rig.widget, rig.controller
    widget.keepHistogramsCheck.setChecked(True)
    _run(rig, qtbot)
    before = {name: entry['products'] for name, entry in controller._kept.items()}
    for detector in rig.detectors.values():
        detector.wait_error = RuntimeError('card unplugged')
    _run(rig, qtbot)
    assert 'run failed' in widget.footerStatus.text()
    assert _owners(rig) == {'A': None, 'B': None}
    assert {n: e['products'] for n, e in controller._kept.items()} == before


def test_one_detector_failing_keeps_the_other_and_says_so(rig, qtbot):
    widget, controller = rig.widget, rig.controller
    widget.keepHistogramsCheck.setChecked(True)
    rig.detectors['B'].wait_error = TimeoutError('no final frame')
    _run(rig, qtbot)
    assert set(controller._kept) == {'A'}
    assert 'B: no final frame' in widget.footerStatus.text()
    assert _owners(rig) == {'A': None, 'B': None}


def test_a_scripts_session_is_not_disturbed(rig, qtbot):
    widget = rig.widget
    widget.keepHistogramsCheck.setChecked(True)
    rig.detectors['B'].configureTimeResolvedProducts(TimeResolvedScanConfig(), owner='script-1')
    _run(rig, qtbot)
    assert 'run failed' in widget.footerStatus.text() and 'B' in widget.footerStatus.text()
    assert _owners(rig) == {'A': None, 'B': 'script-1'}
    assert rig.scan.runs == [] and rig.controller._kept == {}


def test_a_detector_switched_off_is_not_part_of_the_run(rig, qtbot):
    rig.detectors['B'].parameters['enabled'] = SimpleNamespace(value='False')
    rig.widget.keepHistogramsCheck.setChecked(True)
    _run(rig, qtbot)
    assert rig.built == [['A']] and set(rig.controller._kept) == {'A'}


def test_a_scan_panel_scan_is_not_kept_and_arms_nothing(rig, qtbot):
    """Scans the panel did not start: the panel shows their live products
    but opens no session for them, so nothing is kept."""
    widget, controller = rig.widget, rig.controller
    widget.keepHistogramsCheck.setChecked(True)
    rig.detectors['A'].sigTimeResolvedProducts.emit(_live())
    qtbot.waitUntil(lambda: 'A › intensity' in rig.comm.layers
                    or 'A › lifetime' in rig.comm.layers, timeout=2000)
    assert all(d.configured == [] for d in rig.detectors.values())
    assert controller._kept == {}
    assert widget.keptStatusLabel.text() == 'histograms: none kept yet'


def test_the_setting_persists_with_the_panel_state_default_off(rig):
    controller, widget = rig.controller, rig.widget
    assert controller.getComponentState()['keep_histograms'] is False
    widget.keepHistogramsCheck.setChecked(True)
    state = controller.getComponentState()
    assert state['keep_histograms'] is True
    widget.keepHistogramsCheck.setChecked(False)
    controller.applyComponentState(state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    assert widget.keepHistogramsCheck.isChecked()
    old = {k: v for k, v in state.items() if k != 'keep_histograms'}
    widget.keepHistogramsCheck.setChecked(False)
    controller.applyComponentState(old, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    assert not widget.keepHistogramsCheck.isChecked(), 'an older state leaves it off'


def test_the_checkbox_is_locked_while_running(rig, qtbot):
    widget = rig.widget
    rig.scan.gate = threading.Event()
    widget.keepHistogramsCheck.setChecked(True)
    widget.runButton.click()
    assert not widget.keepHistogramsCheck.isEnabled()
    rig.scan.gate.set()
    qtbot.waitUntil(lambda: widget.runButton.isEnabled(), timeout=5000)
    assert widget.keepHistogramsCheck.isEnabled()


# --------------------------------------------------------------------------- #
# On the shipped two-colour mock setup                                         #
# --------------------------------------------------------------------------- #


def test_run_once_keeps_and_saves_both_cubes_on_the_two_colour_mock(qapp, qtbot, tmp_path):
    from imswitch.imcontrol._test.unit.test_lifetime_mock_setup_smoke import _Comm as _SmokeComm
    from imswitch.imcontrol._test.unit.test_time_resolved_multi_detector_workflow import (
        NAMES as MOCK_NAMES,
    )
    from imswitch.imcontrol._test.unit.test_lifetime_mock_setup_smoke import (
        DWELL, SAMPLE_RATE, TWO_COLOUR_SETUP, _Nidaq, _ttl, NX as MX, NY as MY)
    from imswitch.imcontrol._test.unit.test_time_resolved_multi_detector_workflow import _Detectors as _Leasing
    from imswitch.imcontrol.model.managers._scan_execution import PARTICIPANTS_KEY
    from imswitch.imcontrol.model.managers.detectors.SwabianTimeTaggerManager import (
        SwabianTimeTaggerManager, _TTFlimWorker)
    from imswitch.imcontrol.model.managers.TimeTaggerManager import TimeTaggerManager
    from imswitch.imcontrol.model.SetupInfo import SetupInfo
    from imswitch.imcontrol.model.workflows.facade import build_facade_from_master

    memory_limits.reset()
    setup = SetupInfo.from_json(TWO_COLOUR_SETUP.read_text(encoding='utf-8'), infer_missing=True)
    nidaq = _Nidaq()
    card = TimeTaggerManager(setup.timeTagger, setup, nidaq)
    detectors = {name: SwabianTimeTaggerManager(setup.detectors[name], name, nidaq,
                                                timeTaggerManager=card) for name in MOCK_NAMES}
    master = SimpleNamespace(detectorsManager=_Leasing(detectors), timeTaggerManager=card)

    class _Comm2(_SmokeComm):
        def getRecordingFolder(self):
            return str(tmp_path)

    comm = _Comm2()

    class _MockScan:
        runs = 0

        def run_once(self, timeout_s=None):
            _MockScan.runs += 1
            info = {PARTICIPANTS_KEY: list(MOCK_NAMES), 'img_dims': [MX, MY],
                    'img_axes_phys': ['x', 'y'], 'pixel_sizes': [0.1, 0.1],
                    'dwell_time': DWELL / SAMPLE_RATE, 'n_linesteps': 1, 'tot_scan_time_s': 1.0}
            nidaq.sigScanBuilt.emit(info, {'TTLCycleSignalsDict': _ttl()}, [])
            for name in MOCK_NAMES:
                detector = detectors[name]
                detector._activeScanGeneration = detector._preparedScanGeneration
                worker = _TTFlimWorker(detector, detector._preparedScanGeneration)
                worker.sigFrameReady.connect(detector._on_frame_ready)
                worker.signal_done()
                worker.run()

    widget = WidgetFactory(None).createWidget(LifetimeWidget)
    controller = LifetimeController(setupInfo=setup, commChannel=comm, master=master,
                                    widget=widget, factory=None, moduleCommChannel=None)

    def build(names):
        names = [names] if isinstance(names, str) else list(names)
        facade = build_facade_from_master(master, time_resolved_detector_names=names,
                                          hwp_name=None, qwp_name=None)
        facade.scan = _MockScan()
        return facade
    controller._buildFacade = build
    try:
        widget.keepHistogramsCheck.setChecked(True)
        widget.runButton.click()
        qtbot.waitUntil(lambda: widget.runButton.isEnabled(), timeout=20000)
        qtbot.waitUntil(lambda: not controller._workerBusy(), timeout=5000)
        assert _MockScan.runs == 1, widget.footerStatus.text()
        assert set(controller._kept) == set(MOCK_NAMES), widget.footerStatus.text()
        for name in MOCK_NAMES:
            assert controller._kept[name]['products'].cube_counts.shape == (MY, MX, 391)
            assert detectors[name].timeResolvedSessionOwner() is None
        assert 'histograms kept: 2 detectors' in widget.keptStatusLabel.text()
        widget.showAllCheck.setChecked(True)
        widget.saveButton.click()
        qtbot.waitUntil(lambda: widget.footerStatus.text().startswith('saved'), timeout=10000)
        files = sorted(tmp_path.glob('*.h5'))
        assert [re.sub(r'_\d{6}\.h5$', '', f.name) for f in files] == [
            'lifetime_FLIM_green', 'lifetime_FLIM_red']
        loaded = load_run(files[1])
        for name in MOCK_NAMES:
            np.testing.assert_array_equal(loaded[name].cube_counts,
                                          controller._kept[name]['products'].cube_counts)
    finally:
        controller.closeEvent()
