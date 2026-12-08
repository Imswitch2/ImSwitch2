"""The Lifetime panel with several time-resolved detectors: every detector's
last products are kept (selecting one shows them, measurement running or
not), and "Show all detectors" overlays their decay and lifetime histograms
in one colour each."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcontrol._test.unit.test_lifetime_controller import (
    NBINS,
    _Comm,
    _Detectors,
    _FakeDetector,
    _live,
)
from imswitch.imcontrol.controller.controllers.LifetimeController import (
    POOL_MAX_VALUES,
    LifetimeController,
)
from imswitch.imcontrol.model.timeresolved import LiveProducts
from imswitch.imcontrol.view.widgets.LifetimeWidget import (
    OVERLAY_COLORMAP_PENS,
    OVERLAY_CYCLE,
    LifetimeWidget,
    overlayColours,
)
from imswitch.imcontrol.view.widgets.basewidgets import WidgetFactory

pytestmark = pytest.mark.nohardware


def _live_with(nbins=NBINS, binwidth_ns=0.5, tau=2.5, scale=1000.0, lifetime=True, is_final=True):
    """Live products on their own time axis: ``nbins`` bins of ``binwidth_ns``."""
    base = _live(is_final=is_final, lifetime=lifetime)
    t = (np.arange(nbins) + 0.5) * binwidth_ns
    decay = (scale * np.exp(-t / tau)).astype(np.float32)
    values = dict(base.__dict__)
    values.update(t_axis_ns=t, decay_counts=decay, global_tau_ns=tau)
    if lifetime:
        values['lifetime_ns'] = np.where(base.lifetime_ns > 0, tau, 0.0).astype(np.float32)
    return LiveProducts(**values)


def _build(qapp, names=('A', 'B'), colormaps=None):
    detectors = {name: _FakeDetector() for name in names}
    for name, colormap in (colormaps or {}).items():
        detectors[name].colormap = colormap
    comm = _Comm()
    master = SimpleNamespace(detectorsManager=_Detectors(detectors), timeTaggerManager=None)
    widget = WidgetFactory(None).createWidget(LifetimeWidget)
    controller = LifetimeController(setupInfo=SimpleNamespace(), commChannel=comm, master=master,
                                    widget=widget, factory=None, moduleCommChannel=None)
    widget.setDisplay('lifetime')       # the panel opens on the intensity image
    return SimpleNamespace(detectors=detectors, comm=comm, widget=widget, controller=controller)


@pytest.fixture
def two(qapp):
    rig = _build(qapp)
    yield rig
    rig.controller.closeEvent()


def _curve_data(curve):
    x, y = curve.getData()   # (None, None) when empty
    return (np.zeros(0) if x is None else np.asarray(x)), (np.zeros(0) if y is None else np.asarray(y))


def _drain(qtbot, ms=60):
    qtbot.wait(ms)


# --------------------------------------------------------------------------- #
# Feature 1: every detector's last data is kept                                #
# --------------------------------------------------------------------------- #


def test_switching_shows_the_other_detectors_last_decay_without_new_products(two, qtbot):
    widget, comm = two.widget, two.comm
    two.detectors['A'].sigTimeResolvedProducts.emit(_live_with(tau=2.0))
    two.detectors['B'].sigTimeResolvedProducts.emit(_live_with(tau=4.0, scale=500.0))
    qtbot.waitUntil(lambda: 'A › lifetime' in comm.layers, timeout=2000)
    _drain(qtbot)
    a_decay = _curve_data(widget._decayCurve)[1].copy()
    assert a_decay.max() == pytest.approx(1000 * np.exp(-0.25 / 2.0), rel=1e-4)
    assert 'B › lifetime' not in comm.layers

    widget.detectorCombo.setCurrentText('B')   # nothing is emitted from here on
    qtbot.waitUntil(lambda: 'B › lifetime' in comm.layers, timeout=2000)
    b_decay = _curve_data(widget._decayCurve)[1]
    assert b_decay.max() == pytest.approx(500 * np.exp(-0.25 / 4.0), rel=1e-4)
    assert 'A › lifetime' not in comm.layers, "A's layers are gone with A's selection"
    assert float(comm.layers['B › lifetime'][0].max()) == pytest.approx(4.0)
    assert 'Valid pixels: 23' in widget.histStatLabel.text()
    assert 'phasor (g, s): (' in widget.phasorLabel.text()

    widget.detectorCombo.setCurrentText('A')   # and back: A was kept too
    qtbot.waitUntil(lambda: 'A › lifetime' in comm.layers, timeout=2000)
    np.testing.assert_allclose(_curve_data(widget._decayCurve)[1], a_decay)


def test_a_detector_that_never_produced_shows_the_empty_state(qapp, qtbot):
    rig = _build(qapp, names=('A', 'B', 'C'))
    try:
        widget, comm = rig.widget, rig.comm
        rig.detectors['A'].sigTimeResolvedProducts.emit(_live())
        qtbot.waitUntil(lambda: 'A › lifetime' in comm.layers, timeout=2000)
        widget.detectorCombo.setCurrentText('C')
        qtbot.waitUntil(lambda: 'A › lifetime' not in comm.layers, timeout=2000)
        assert _curve_data(widget._decayCurve)[0].size == 0
        assert 'no frame yet' in widget._decayInfo.text()
        assert 'Valid pixels: 0' in widget.histStatLabel.text()
        assert 'phasor (g, s): —' in widget.phasorLabel.text()
        assert not any(name.startswith('C') for name in comm.layers)
    finally:
        rig.controller.closeEvent()


def test_products_of_an_unselected_detector_only_fill_its_cache(two, qtbot, monkeypatch):
    widget, comm, controller = two.widget, two.comm, two.controller
    two.detectors['A'].sigTimeResolvedProducts.emit(_live_with(tau=2.0))
    qtbot.waitUntil(lambda: 'A › lifetime' in comm.layers, timeout=2000)
    before = _curve_data(widget._decayCurve)[1].copy()
    calls = []
    for method in ('updateDecay', 'updateLifetimeHistogram', 'updatePhasor', 'updateScatter'):
        original = getattr(widget, method)
        monkeypatch.setattr(widget, method, lambda *a, _o=original, _m=method, **k: (
            calls.append(_m), _o(*a, **k))[1])
    upserts = []
    two.comm.sigUpsertStaticLayer.connect(lambda *a: upserts.append(a[0]))

    two.detectors['B'].sigTimeResolvedProducts.emit(_live_with(tau=4.0))
    _drain(qtbot)
    assert calls == [] and upserts == [], "nothing is drawn for a detector that is not selected"
    assert 'B › lifetime' not in comm.layers
    np.testing.assert_allclose(_curve_data(widget._decayCurve)[1], before)
    assert controller._cache['B']['_lastLive'] is not None
    assert controller._cache['B']['_lastDecay']['counts'] is not None


def test_each_detector_keeps_its_own_pooled_sample_capped(two, qtbot, monkeypatch):
    widget, controller = two.widget, two.controller
    widget.accumulateHistCheck.setChecked(True)
    two.detectors['A'].sigTimeResolvedProducts.emit(_live_with(tau=2.0))
    two.detectors['B'].sigTimeResolvedProducts.emit(_live_with(tau=4.0))
    two.detectors['B'].sigTimeResolvedProducts.emit(_live_with(tau=4.0))
    _drain(qtbot)
    assert controller._pooledSeen == 23
    assert controller._cache['B']['_pooledSeen'] == 46
    widget.detectorCombo.setCurrentText('B')
    qtbot.waitUntil(lambda: 'Valid pixels: 46' in widget.histStatLabel.text(), timeout=2000)
    assert controller._pooledSeen == 46 and controller._cache['A']['_pooledSeen'] == 23
    # The cap applies to every detector's pool
    monkeypatch.setattr('imswitch.imcontrol.controller.controllers.LifetimeController.POOL_MAX_VALUES', 30)
    two.detectors['A'].sigTimeResolvedProducts.emit(_live_with(tau=2.0))
    _drain(qtbot)
    assert controller._cache['A']['_pooledLifetimes'][0].size == 30
    assert POOL_MAX_VALUES == 1_000_000
    widget.accumulateHistCheck.setChecked(False)
    assert controller._cache['A']['_pooledLifetimes'] == [] and controller._pooledLifetimes == []


def test_slots_run_on_the_gui_thread_and_are_all_disconnected_at_close(two, qtbot, monkeypatch):
    controller = two.controller
    seen = []
    original = controller._cacheLiveProducts
    monkeypatch.setattr(controller, '_cacheLiveProducts',
                        lambda name, live: (seen.append(threading.get_ident()), original(name, live)))
    gui = threading.get_ident()
    worker = threading.Thread(
        target=lambda: two.detectors['B'].sigTimeResolvedProducts.emit(_live_with()))
    worker.start()
    worker.join()
    qtbot.waitUntil(lambda: bool(seen), timeout=2000)
    assert seen == [gui], "queued from the worker thread to the GUI thread"

    for detector in two.detectors.values():
        assert detector.receivers(detector.sigTimeResolvedProducts) == 1
    controller.closeEvent()
    for detector in two.detectors.values():
        assert detector.receivers(detector.sigTimeResolvedProducts) == 0
    assert controller._productSlots == {}


def test_the_run_path_still_targets_the_selected_detector(two, qtbot, monkeypatch):
    widget, controller = two.widget, two.controller
    widget.detectorCombo.setCurrentText('B')
    asked = []

    def build(name):
        asked.append(name)
        raise RuntimeError('no facade in this test')
    monkeypatch.setattr(controller, '_buildFacade', build)
    widget.runButton.click()
    qtbot.waitUntil(lambda: widget.runButton.isEnabled(), timeout=5000)
    assert asked == ['B']
    widget.settingFields['t0_ps'].setValue(1300)
    assert ('t0_ps', 1300) in two.detectors['B'].writes and not two.detectors['A'].writes
    # A run's products land on the selected detector's state, A's cache is untouched
    controller._onRunProducts(_run_products())
    assert controller._lastProducts is not None and controller._cache['A']['_lastProducts'] is None


def test_a_run_finishing_after_the_selection_changed_files_its_result_under_its_detector(
        two, qtbot, monkeypatch):
    widget, controller, comm = two.widget, two.controller, two.comm
    assert controller._detectorName == 'A' and not widget.keepHistogramsCheck.isChecked()
    release = threading.Event()

    class _Workflow:
        def __init__(self, facade, params):
            pass

        def run(self):
            release.wait(5)
            return SimpleNamespace(products=_run_products())
    monkeypatch.setattr('imswitch.imcontrol.model.workflows.time_resolved.TimeResolvedScanWorkflow',
                        _Workflow)
    monkeypatch.setattr(controller, '_buildFacade', lambda name: object())
    widget.runButton.click()                      # on A
    widget.detectorCombo.setCurrentText('B')      # B selected before A's run completes
    release.set()
    qtbot.waitUntil(lambda: widget.runButton.isEnabled(), timeout=5000)

    assert controller._detectorName == 'B' and controller._lastProducts is None
    assert 'B › lifetime' not in comm.layers
    widget.detectorCombo.setCurrentText('A')
    qtbot.waitUntil(lambda: 'A › lifetime' in comm.layers, timeout=2000)
    assert controller._lastProducts is not None
    assert float(comm.layers['A › lifetime'][0].max()) == pytest.approx(2.5)


def _run_products():
    from imswitch.imcontrol._test.unit.test_lifetime_controller import _products
    return _products()


# --------------------------------------------------------------------------- #
# Feature 2: Show all detectors                                                #
# --------------------------------------------------------------------------- #


def test_the_control_is_only_there_with_more_than_one_detector(qapp, two):
    assert not two.widget.showAllCheck.isHidden()
    assert not two.widget.showAllCheck.isChecked(), "off by default"
    single = _build(qapp, names=('only',))
    try:
        assert single.widget.showAllCheck.isHidden()
        assert not single.widget.isShowAll()
        single.detectors['only'].sigTimeResolvedProducts.emit(_live())
        assert single.widget.overlayDetectors() == []
    finally:
        single.controller.closeEvent()


def test_overlay_draws_one_curve_per_detector_on_its_own_axis_with_a_legend(two, qtbot):
    widget = two.widget
    two.detectors['A'].sigTimeResolvedProducts.emit(_live_with(nbins=20, binwidth_ns=0.5, tau=2.0))
    two.detectors['B'].sigTimeResolvedProducts.emit(_live_with(nbins=50, binwidth_ns=0.1, tau=4.0))
    _drain(qtbot)
    widget.showAllCheck.setChecked(True)
    assert widget.overlayDetectors() == ['A', 'B']
    assert widget.overlayLegendNames() == ['A', 'B']
    assert not widget._decayCurve.isVisible()
    ax, ay = _curve_data(widget._overlayDecay['A'])
    bx, by = _curve_data(widget._overlayDecay['B'])
    assert ax.size == 20 and ax[1] - ax[0] == pytest.approx(0.5)
    assert bx.size == 50 and bx[1] - bx[0] == pytest.approx(0.1), "plotted on its own time axis"
    colours = [widget._overlayDecay[n].opts['pen'].color().getRgb()[:3] for n in 'AB']
    assert colours[0] != colours[1] and colours[0] == widget.overlayColour('A')
    # the selected detector (A) is thicker and on top
    assert widget._overlayDecay['A'].opts['pen'].widthF() > widget._overlayDecay['B'].opts['pen'].widthF()
    assert widget._overlayDecay['A'].zValue() > widget._overlayDecay['B'].zValue()
    # the lifetime histogram too, in the same colours
    assert set(widget._overlayHist) == {'A', 'B'} and not widget._histBars.isVisible()
    assert widget._overlayHist['B'].opts['pen'].color().getRgb()[:3] == colours[1]

    # selecting B moves the thick curve; the fit text etc. follow the selection
    widget.detectorCombo.setCurrentText('B')
    assert widget._overlayDecay['B'].zValue() > widget._overlayDecay['A'].zValue()
    assert widget._overlayDecay['B'].opts['pen'].widthF() > widget._overlayDecay['A'].opts['pen'].widthF()
    assert f'{50}×100 ps' in widget._decayInfo.text()


def test_overlay_follows_live_products_of_every_detector(two, qtbot):
    widget = two.widget
    widget.showAllCheck.setChecked(True)
    assert widget.overlayDetectors() == ['A', 'B'], "a legend entry each, before any data"
    two.detectors['B'].sigTimeResolvedProducts.emit(_live_with(nbins=30, binwidth_ns=0.2, scale=700.0))
    _drain(qtbot)
    bx, by = _curve_data(widget._overlayDecay['B'])
    assert bx.size == 30 and by.max() == pytest.approx(700 * np.exp(-0.1 / 2.5), rel=1e-4)
    assert _curve_data(widget._overlayDecay['A'])[0].size == 0
    assert _curve_data(widget._overlayHist['B'])[0].size > 0
    two.detectors['A'].sigTimeResolvedProducts.emit(_live_with(scale=300.0))
    _drain(qtbot)
    assert _curve_data(widget._overlayDecay['A'])[0].size == NBINS
    assert _curve_data(widget._overlayDecay['B'])[0].size == 30, "B is untouched by A's frame"


def test_overlay_off_restores_the_single_detector_display(two, qtbot):
    widget = two.widget
    two.detectors['A'].sigTimeResolvedProducts.emit(_live_with(tau=2.0))
    two.detectors['B'].sigTimeResolvedProducts.emit(_live_with(tau=4.0))
    _drain(qtbot)
    single = _curve_data(widget._decayCurve)[1].copy()
    widget.showAllCheck.setChecked(True)
    widget.showAllCheck.setChecked(False)
    assert widget.overlayDetectors() == [] and widget._overlayHist == {}
    assert widget.overlayLegendNames() == []
    assert widget._decayCurve.isVisible() and widget._histBars.isVisible()
    np.testing.assert_allclose(_curve_data(widget._decayCurve)[1], single)
    assert 'Valid pixels: 23' in widget.histStatLabel.text()
    # and unselected products draw nothing again
    two.detectors['B'].sigTimeResolvedProducts.emit(_live_with(tau=4.0))
    _drain(qtbot)
    assert widget.overlayDetectors() == []


def test_overlay_colours_come_from_the_colormap_else_a_fixed_cycle(qapp):
    colours = overlayColours({'g': 'green', 'r': 'red', 'x': None, 'y': 'gray'})
    assert colours['g'] == OVERLAY_COLORMAP_PENS['green'] and colours['r'] == OVERLAY_COLORMAP_PENS['red']
    assert colours['x'] in OVERLAY_CYCLE and colours['y'] in OVERLAY_CYCLE
    assert len(set(colours.values())) == 4
    assert overlayColours({'a': None, 'b': None}) == overlayColours({'a': None, 'b': None})
    assert overlayColours({'a': 'GREEN', 'b': 'green'})['a'] == OVERLAY_COLORMAP_PENS['green']
    assert overlayColours({'a': 'green', 'b': 'green'})['b'] != OVERLAY_COLORMAP_PENS['green']
    assert overlayColours({'a': 5, 'b': object()})['a'] in OVERLAY_CYCLE

    rig = _build(qapp, colormaps={'A': 'green', 'B': 'red'})
    try:
        rig.widget.showAllCheck.setChecked(True)
        assert rig.widget.overlayColour('A') == OVERLAY_COLORMAP_PENS['green']
        assert rig.widget.overlayColour('B') == OVERLAY_COLORMAP_PENS['red']
        rig.widget.detectorCombo.setCurrentText('B')   # not dependent on the selection
        assert rig.widget.overlayColour('A') == OVERLAY_COLORMAP_PENS['green']
    finally:
        rig.controller.closeEvent()
