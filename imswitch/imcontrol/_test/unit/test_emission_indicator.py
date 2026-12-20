"""The main window's laser emission indicator and the Laser panel's switch
position. Simulated only: the indicator follows the commanded state."""

import threading
from types import SimpleNamespace

import pytest
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.model import SharedAttributes
from imswitch.imcommon.view.guitools import theme_tokens as tokens
from imswitch.imcontrol.controller.emission_indicator import EmissionIndicatorBridge
from imswitch.imcontrol.model import Options
from imswitch.imcontrol.model.emission_state import EmissionState
from imswitch.imcontrol.view.emission_indicator import EmissionIndicator
from imswitch.imcontrol.view.widgets.LaserWidget import LaserWidget


def _key(name):
    return ('Laser', name, 'Enabled')


# --- EmissionState (Qt-free) ----------------------------------------------

def test_state_follows_enabled_in_setup_order():
    state = EmissionState([('405', '#8000ff'), ('488', '#00ffff'), ('640', '#ff0000')])
    assert state.summary() == 'Lasers off'
    assert state.update(_key('640'), True)
    assert state.update(_key('405'), True)
    assert state.onLasers() == [('405', '#8000ff'), ('640', '#ff0000')]
    assert state.summary() == 'On: 405, 640'
    assert not state.update(_key('405'), True)            # no change
    assert state.update(_key('405'), False)
    assert state.onLasers() == [('640', '#ff0000')]


def test_state_ignores_other_attributes():
    state = EmissionState([('488', None)])
    assert not state.update(('Laser', '488', 'Value'), 50)
    assert not state.update(('Detector', 'cam', 'Enabled'), True)
    assert not state.update(('ScanStage', 'x'), True)
    assert state.onLasers() == []


def test_a_refused_switch_put_back_by_the_controller_is_followed():
    # LaserController sets Enabled, then puts the previous value back
    # (confirmed=False) when the device refuses: the indicator follows both.
    state = EmissionState([('488', None)])
    assert state.update(_key('488'), True)
    assert state.update(_key('488'), False)
    assert state.summary() == 'Lasers off'


def test_unknown_laser_is_followed_after_the_known_ones():
    state = EmissionState([('488', None)])
    state.update(_key('extra'), True)
    state.update(_key('488'), True)
    assert [n for n, _ in state.onLasers()] == ['488', 'extra']


def test_many_lasers_are_counted():
    state = EmissionState([(str(n), None) for n in range(4)])
    state.load({_key(str(n)): True for n in range(4)})
    assert state.summary() == '4 lasers on'


# --- Indicator and bridge ---------------------------------------------------

def test_indicator_shows_off_and_on(qtbot):
    indicator = EmissionIndicator()
    qtbot.addWidget(indicator)
    assert indicator.text() == 'Lasers off'
    assert tokens.MUTED in indicator.styleSheet()
    indicator.setLasers([('Mock <488> laser', '#00ffff')])
    assert '&lt;488&gt;' in indicator.text() and '#00ffff' in indicator.text()
    assert tokens.WARN in indicator.styleSheet() and indicator.text().startswith('Laser on: ')
    assert 'commanded state' in indicator.toolTip()


def test_bridge_loads_current_state_and_follows_changes(qtbot):
    attrs = SharedAttributes()
    attrs[_key('488')] = True
    setupInfo = SimpleNamespace(lasers={'488': SimpleNamespace(wavelength=488),
                                        '640': SimpleNamespace(wavelength=640)})
    indicator = EmissionIndicator()
    qtbot.addWidget(indicator)
    bridge = EmissionIndicatorBridge(attrs, setupInfo, indicator)
    assert [n for n, _ in indicator.lasers()] == ['488']
    attrs[_key('640')] = True
    assert [n for n, _ in indicator.lasers()] == ['488', '640']
    attrs[_key('488')] = False
    attrs[_key('640')] = False
    assert indicator.text() == 'Lasers off'
    assert bridge.state.summary() == 'Lasers off'


def test_bridge_updates_on_the_gui_thread_when_set_from_a_worker(qtbot):
    attrs = SharedAttributes()
    indicator = EmissionIndicator()
    qtbot.addWidget(indicator)
    seen = []
    original = indicator.setLasers

    def record(lasers, summary=None):
        seen.append(QtCore.QThread.currentThread() is QtWidgets.QApplication.instance().thread())
        original(lasers, summary)

    indicator.setLasers = record
    bridge = EmissionIndicatorBridge(attrs, SimpleNamespace(lasers={}), indicator)  # noqa: F841 (kept alive)
    worker = threading.Thread(target=lambda: attrs.__setitem__(_key('488'), True))
    worker.start()
    worker.join()
    qtbot.waitUntil(lambda: len(seen) >= 2, timeout=2000)
    assert all(seen)
    assert [n for n, _ in indicator.lasers()] == ['488']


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
