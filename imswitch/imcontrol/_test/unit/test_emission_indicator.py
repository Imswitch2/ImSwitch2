"""The main window's laser emission indicator and the Laser panel's switch
position. Simulated only: the indicator follows the commanded state."""

import threading
from types import SimpleNamespace

import pytest
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.model import SharedAttributes
from imswitch.imcommon.view.guitools import theme_tokens as tokens
from imswitch.imcontrol.controller.emission_indicator import EmissionIndicatorBridge, laserColours
from imswitch.imcontrol.model import Options
from imswitch.imcontrol.model.emission_state import EmissionState
from imswitch.imcontrol.view.emission_indicator import EmissionIndicator
from imswitch.imcontrol.view.widgets.LaserWidget import LaserWidget


def _key(name):
    return ('Laser', name, 'Enabled')


# --- EmissionState (Qt-free) ----------------------------------------------

def _offState(names=('405', '488', '640')):
    state = EmissionState([(n, None) for n in names])
    state.load({_key(n): False for n in names})
    return state


def test_state_follows_enabled_in_setup_order():
    state = EmissionState([('405', '#8000ff'), ('488', '#00ffff'), ('640', '#ff0000')])
    state.load({_key(n): False for n in ('405', '488', '640')})
    assert state.summary() == 'Lasers off' and state.kind() == 'off'
    assert state.update(_key('640'), True)
    assert state.update(_key('405'), True)
    assert state.onLasers() == [('405', '#8000ff'), ('640', '#ff0000')]
    assert state.summary() == 'Lasers on: 405, 640'
    assert not state.update(_key('405'), True)            # no change
    assert state.update(_key('405'), False)
    assert state.summary() == 'Laser on: 640'


def test_a_laser_that_never_reported_is_unknown_not_off():
    # LaserController publishes no Enabled for a laser whose start-up
    # switch-off failed (_laserStateUnknown), nor without a Laser panel.
    state = EmissionState([('405', None), ('488', None)])
    state.update(_key('488'), False)
    assert state.kind() == 'unknown'
    assert state.summary() == 'Laser state unknown: 405'
    state.update(_key('405'), False)
    assert state.summary() == 'Lasers off'


def test_a_running_scan_is_its_own_state_whatever_enabled_says():
    # Scans switch their lasers through the managers without publishing
    # Enabled; separated mode even publishes False just before arming.
    state = _offState()
    assert state.setScanRunning(True)
    assert state.kind() == 'scan'
    assert state.summary() == 'Scan running'
    assert 'switches its own lasers' in state.details()
    state.update(_key('488'), True)
    assert 'Switched on: 488' in state.details()
    assert state.setScanRunning(False)
    assert state.kind() == 'on'


def test_state_ignores_other_attributes():
    state = _offState(('488',))
    assert not state.update(('Laser', '488', 'Value'), 50)
    assert not state.update(('Detector', 'cam', 'Enabled'), True)
    assert not state.update(('ScanStage', 'x'), True)
    assert state.summary() == 'Lasers off'


def test_unknown_laser_is_followed_after_the_known_ones():
    state = _offState(('488',))
    state.update(_key('extra'), True)
    state.update(_key('488'), True)
    assert [n for n, _ in state.onLasers()] == ['488', 'extra']


# --- Indicator and bridge ---------------------------------------------------

def _channel(attrs):
    class Channel(QtCore.QObject):
        sigScanStarting = QtCore.Signal()
        sigScanEnded = QtCore.Signal()
    channel = Channel()
    channel.sharedAttrs = attrs
    return channel


def _setup(*wavelengths):
    return SimpleNamespace(lasers={str(w): SimpleNamespace(wavelength=w) for w in wavelengths})


def test_indicator_states(qtbot):
    indicator = EmissionIndicator()
    qtbot.addWidget(indicator)
    assert indicator.text() == 'Lasers off' and tokens.MUTED in indicator.styleSheet()
    indicator.setState('on', [('Mock <488> laser', '#00ffff')], 'Laser on: Mock <488> laser')
    assert indicator.text() == 'Laser on: Mock <488> laser'     # plain text
    assert tokens.WARN in indicator.styleSheet()
    assert len(indicator.findChildren(QtWidgets.QLabel, 'emissionSwatch')) == 1
    indicator.setState('scan', [], 'Scan running', 'A scan is running.')
    assert indicator.toolTip().startswith('A scan is running.')
    assert tokens.WARN_FILL in indicator.styleSheet()
    assert 'commanded state' in indicator.toolTip()


@pytest.mark.parametrize('shownBeforeState', [True, False])
def test_indicator_in_a_menu_bar_grows_with_its_text(qtbot, shownBeforeState):
    """A menu bar sizes its corner widget only when the bar is resized: the
    indicator kept the width of 'Lasers off' and cut 'Laser on: 640' off."""
    window = QtWidgets.QMainWindow()
    qtbot.addWidget(window)
    window.menuBar().addMenu('File')
    indicator = EmissionIndicator()
    window.menuBar().setCornerWidget(indicator, QtCore.Qt.TopRightCorner)
    indicator.hide()                      # as ImConMainView mounts it
    window.resize(900, 300)
    window.show()
    lasers = [('405 (ON)', '#8200c8'), ('488 (EXC)', '#00ffff')]
    if shownBeforeState:
        indicator.show()
    indicator.setState('on', lasers, 'Lasers on: 405 (ON), 488 (EXC)')
    indicator.show()
    QtWidgets.QApplication.processEvents()
    assert indicator.width() >= indicator.sizeHint().width()
    assert indicator.geometry().right() <= window.menuBar().width()
    indicator.setState('off', [], 'Lasers off')
    QtWidgets.QApplication.processEvents()
    narrow = indicator.width()
    indicator.setState('scan', [], 'Scan running')
    QtWidgets.QApplication.processEvents()
    assert indicator.width() >= indicator.sizeHint().width() > narrow


def test_bridge_loads_current_state_and_follows_changes(qtbot):
    attrs = SharedAttributes()
    attrs[_key('488')] = True
    attrs[_key('640')] = False
    indicator = EmissionIndicator()
    qtbot.addWidget(indicator)
    channel = _channel(attrs)
    bridge = EmissionIndicatorBridge(channel, _setup(488, 640), indicator)
    assert [n for n, _ in indicator.lasers()] == ['488']
    attrs[_key('640')] = True
    assert [n for n, _ in indicator.lasers()] == ['488', '640']
    attrs[_key('488')] = False
    attrs[_key('640')] = False
    assert indicator.text() == 'Lasers off'
    channel.sigScanStarting.emit()
    assert indicator.kind() == 'scan'
    channel.sigScanEnded.emit()
    assert indicator.text() == 'Lasers off'
    assert bridge.state.kind() == 'off'


def test_bridge_shows_lasers_without_a_state_as_unknown(qtbot):
    indicator = EmissionIndicator()
    qtbot.addWidget(indicator)
    bridge = EmissionIndicatorBridge(_channel(SharedAttributes()), _setup(405), indicator)  # noqa: F841
    assert indicator.kind() == 'unknown' and indicator.text() == 'Laser state unknown: 405'


def test_a_switch_refused_and_put_back_is_shown_as_put_back(qtbot):
    # LaserController's slot is connected before the bridge and puts the
    # previous value back from inside the first emit: the bridge must show
    # the stored value, not the stale emitted one.
    attrs = SharedAttributes()
    attrs[_key('405')] = False

    def refuse(key, value):
        if key == _key('405') and value is True:
            attrs[_key('405')] = False

    attrs.sigAttributeSet.connect(refuse)
    indicator = EmissionIndicator()
    qtbot.addWidget(indicator)
    bridge = EmissionIndicatorBridge(_channel(attrs), _setup(405), indicator)  # noqa: F841
    attrs[_key('405')] = True
    assert attrs[_key('405')] is False
    assert indicator.text() == 'Lasers off'


def test_bridge_updates_on_the_gui_thread_when_set_from_a_worker(qtbot):
    attrs = SharedAttributes()
    indicator = EmissionIndicator()
    qtbot.addWidget(indicator)
    seen = []
    original = indicator.setState

    def record(*args):
        seen.append(QtCore.QThread.currentThread() is QtWidgets.QApplication.instance().thread())
        original(*args)

    indicator.setState = record
    bridge = EmissionIndicatorBridge(_channel(attrs), _setup(), indicator)  # noqa: F841 (kept alive)
    worker = threading.Thread(target=lambda: attrs.__setitem__(_key('488'), True))
    worker.start()
    worker.join()
    qtbot.waitUntil(lambda: len(seen) >= 2, timeout=2000)
    assert all(seen)
    assert [n for n, _ in indicator.lasers()] == ['488']


@pytest.mark.parametrize('wavelength', [405, 1064])
def test_every_laser_gets_a_css_colour(wavelength):
    colour = laserColours(_setup(wavelength))[0][1]
    assert colour is None or (isinstance(colour, str) and colour.startswith('#'))


# --- Laser panel: the switch stays visible ----------------------------------

@pytest.mark.parametrize('width', [320, 420])
def test_emission_switch_is_visible_in_a_narrow_panel(qtbot, width):
    # Under the application's stylesheet, as in the program: its paddings
    # are what made the rows wider than a narrow dock.
    from imswitch.imcommon.view.guitools.stylesheet import getBaseStyleSheet
    widget = LaserWidget(options=Options(setupFileName='mock.json'))
    widget.setStyleSheet(getBaseStyleSheet())
    qtbot.addWidget(widget)
    widget.addLaser('405 nm', 'mW', 1, 405, valueRange=(0, 200))
    widget.addLaser('561 nm', 'mW', 1, 561, valueRange=(0, 150),
                    frequencyRange=(1, 1000, 50))
    widget.resize(width, 400)
    widget.show()
    qtbot.waitExposed(widget)
    viewport = widget.scrollArea.viewport()
    for name, module in widget.laserModules.items():
        switch = module.enableButton
        assert switch.isVisible(), name
        topLeft = switch.mapTo(viewport, QtCore.QPoint(0, 0))
        rect = QtCore.QRect(topLeft, switch.size())
        assert viewport.rect().contains(rect), (name, rect, viewport.rect())
