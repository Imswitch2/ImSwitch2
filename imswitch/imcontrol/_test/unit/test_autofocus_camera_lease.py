"""When the Autofocus panel holds its camera.

The panel used to take its FOCUS lease in the controller's constructor and
keep it until ImSwitch closed, so merely having the panel -- or adding it
while ImSwitch runs -- started the focus camera. It now takes the lease when
a focus search starts and lets go when the search is over, the way closing
the panel always did. What a search does in between is unchanged.
"""

import threading
from types import SimpleNamespace

import numpy as np
import pytest
from qtpy import QtCore, QtWidgets

from imswitch.imcontrol.controller.controllers.AutofocusController import (
    AutofocusController,
)
from imswitch.imcontrol.model.managers._acquisition_leases import LeasePurpose


pytestmark = pytest.mark.nohardware

_MODULE = 'imswitch.imcontrol.controller.controllers.AutofocusController'


class _CommChannel(QtCore.QObject):
    sigScanStarting = QtCore.Signal()
    sigScanEnded = QtCore.Signal()


class _DetectorsManager:
    """Records acquire/release; can refuse an acquire."""

    def __init__(self, detector):
        self._detector = detector
        self.acquired = []
        self.released = []
        self.refuse = None

    def acquire(self, names, purpose):
        if self.refuse is not None:
            raise self.refuse
        handle = f'lease-{len(self.acquired) + 1}'
        self.acquired.append((tuple(names), purpose, handle))
        return handle

    def release(self, handle):
        self.released.append(handle)

    def __getitem__(self, name):
        return self._detector

    @property
    def held(self):
        return len(self.acquired) - len(self.released)


class _Positioner:
    def __init__(self):
        self.position = {'Z': 50.0}
        self.moves = []

    def setPosition(self, value, axis):
        self.position[axis] = value
        self.moves.append(value)


class _Widget:
    def __init__(self):
        self.focusButton = QtWidgets.QPushButton('Autofocus')
        self.focusButton.setCheckable(True)
        self.focusPlotCurve = SimpleNamespace(setData=lambda *a: None)
        self.zStepRangeEdit = QtWidgets.QLineEdit('20')
        self.zStepSizeEdit = QtWidgets.QLineEdit('10')


def _controller(detectorsManager, positioner, autofocus=True):
    setupInfo = SimpleNamespace(autofocus=SimpleNamespace(
        camera='CAM', positioner='STAGE', settleTimeMs=0.0,
    ) if autofocus else None)
    master = SimpleNamespace(
        detectorsManager=detectorsManager,
        positionersManager={'STAGE': positioner},
    )
    widget = _Widget()
    controller = AutofocusController(
        setupInfo=setupInfo, commChannel=_CommChannel(), master=master,
        widget=widget, factory=None, moduleCommChannel=None,
    )
    return controller, widget


@pytest.fixture
def frames(monkeypatch):
    """A sharp frame at Z=50, blurrier away from it, always fresh."""
    gate = {'event': None}

    def grab(detector, key, should_stop, logger):
        if gate['event'] is not None:
            gate['event'].wait(5)
        z = detector.positioner.position['Z']
        rng = np.random.default_rng(0)
        image = rng.random((16, 16)) * np.exp(-((z - 50.0) / 10.0) ** 2)
        return image, True

    monkeypatch.setattr(f'{_MODULE}.grab_fresh_frame', grab)
    return gate


@pytest.fixture
def rig():
    positioner = _Positioner()
    detector = SimpleNamespace(positioner=positioner)
    return _DetectorsManager(detector), positioner


def test_building_the_panel_starts_no_camera(qapp, rig):
    manager, positioner = rig
    controller, _ = _controller(manager, positioner)

    assert manager.acquired == []
    assert controller.shutdownComplete()


def test_a_search_leases_the_camera_and_lets_it_go_afterwards(qtbot, rig, frames):
    manager, positioner = rig
    controller, widget = _controller(manager, positioner)

    controller.autoFocus(20.0, 10.0)

    assert manager.acquired == [(('CAM',), LeasePurpose.FOCUS, 'lease-1')]
    qtbot.waitUntil(lambda: manager.released == ['lease-1'], timeout=5000)
    # The search itself is what it was: it swept Z and ended on the peak.
    assert positioner.moves[:3] == [40.0, 50.0, 60.0]
    assert abs(positioner.moves[-1] - 50.0) < 5.0
    assert widget.focusButton.isEnabled()
    assert controller.shutdownComplete()


def test_each_search_takes_and_returns_its_own_lease(qtbot, rig, frames):
    manager, positioner = rig
    controller, _ = _controller(manager, positioner)

    for expected in (1, 2):
        controller.autoFocus(20.0, 10.0)
        qtbot.waitUntil(lambda: len(manager.released) == expected, timeout=5000)

    assert [handle for *_, handle in manager.acquired] == ['lease-1', 'lease-2']
    assert manager.released == ['lease-1', 'lease-2']


def test_a_camera_that_cannot_start_starts_no_search(qapp, rig, frames):
    manager, positioner = rig
    manager.refuse = RuntimeError('Not connected: CAM')
    controller, widget = _controller(manager, positioner)

    controller.autoFocus(20.0, 10.0)

    assert controller._focusThread is None
    assert controller._focusing is False
    assert positioner.moves == []
    assert widget.focusButton.isEnabled()
    assert manager.released == []


def test_a_rejected_request_during_a_search_keeps_the_camera(qtbot, rig, frames):
    """Invalid input lands in _onFocusStopped too; it must not take the
    camera away from the worker still reading it."""
    manager, positioner = rig
    frames['event'] = threading.Event()
    controller, _ = _controller(manager, positioner)

    controller.autoFocus(20.0, 10.0)
    controller.autoFocus(0, 10.0)   # rejected: not a positive range

    assert manager.released == []
    assert manager.held == 1
    frames['event'].set()
    qtbot.waitUntil(lambda: manager.released == ['lease-1'], timeout=5000)


def test_closing_during_a_search_still_releases_once(qtbot, qapp, rig, frames):
    manager, positioner = rig
    frames['event'] = threading.Event()
    controller, _ = _controller(manager, positioner)

    controller.autoFocus(20.0, 10.0)
    threading.Timer(0.2, frames['event'].set).start()
    controller.closeEvent()
    qtbot.waitUntil(lambda: manager.released == ['lease-1'], timeout=5000)
    qapp.processEvents()

    assert manager.released == ['lease-1']
    assert controller.shutdownComplete()


def test_a_panel_without_an_autofocus_section_touches_nothing(qapp, rig):
    manager, positioner = rig
    controller, _ = _controller(manager, positioner, autofocus=False)

    controller.closeEvent()

    assert manager.acquired == [] and manager.released == []


# -- what the search finds, and what the panel says about it -------------------

def test_the_focus_is_found_on_a_peak_much_narrower_than_the_sweep():
    """One parabola through a wide sweep is dominated by the flat wings; the
    peak and its two neighbours are not."""
    from imswitch.imcontrol.controller.controllers.AutofocusController import estimateFocus

    z = np.linspace(-5.0, 5.0, 21)
    sharpness = 400.0 + 200.0 * np.exp(-((z - 0.2) / 0.4) ** 2) - 3.0 * np.abs(z + 2.0)
    found, at_edge = estimateFocus(z, sharpness)

    assert not at_edge
    assert abs(found - 0.2) < 0.15
    whole_sweep = np.polyfit(z, sharpness, 2)
    assert abs(-whole_sweep[1] / (2 * whole_sweep[0]) - 0.2) > 0.5     # what it replaced


def test_a_peak_at_the_end_of_the_range_is_reported_as_such():
    from imswitch.imcontrol.controller.controllers.AutofocusController import estimateFocus

    z = np.linspace(6.0, 8.0, 21)
    found, at_edge = estimateFocus(z, 100.0 - z)            # still rising towards lower Z

    assert (found, at_edge) == (6.0, True)


def test_the_panel_says_where_the_search_ended(qtbot, rig, frames):
    manager, positioner = rig
    controller, widget = _controller(manager, positioner)
    said = []
    widget.setStatus = said.append

    controller.autoFocus(20.0, 10.0)
    qtbot.waitUntil(lambda: manager.released == ['lease-1'], timeout=5000)
    qtbot.waitUntil(lambda: any(text.startswith('Focus at Z') for text in said), timeout=5000)

    assert said[0].startswith('Searching 20 µm in steps of 10 µm')
    assert said[-1].startswith('Focus at Z = 50.00 µm (was 50.00)')


def test_a_step_typed_in_nm_is_refused_not_run_for_minutes(qapp, rig):
    manager, positioner = rig
    controller, widget = _controller(manager, positioner)
    said = []
    widget.setStatus = said.append

    controller.autoFocus(10.0, 0.001)

    assert manager.acquired == [] and positioner.moves == []
    assert '10000 frames' in said[-1]


def test_the_real_panel_asks_for_micrometres_and_a_modest_sweep(qapp):
    from imswitch.imcontrol._test import optionsBasic
    from imswitch.imcontrol.view.widgets.AutofocusWidget import AutofocusWidget

    panel = AutofocusWidget(optionsBasic)
    try:
        assert panel.zStepRangeLabel.text() == 'Range (µm)'
        assert panel.zStepSizeLabel.text() == 'Step (µm)'
        assert float(panel.zStepRangeEdit.text()) == 10.0
        assert float(panel.zStepSizeEdit.text()) == 0.5
        panel.showSearch([0.0, 1.0, 2.0], [1.0, 3.0, 2.0], 1.1)
        assert panel.focusMarker.isVisible() and panel.focusMarker.value() == 1.1
        panel.setStatus('Focus at Z = 1.10 µm (was 0.00)')
        assert panel.statusLabel.text().startswith('Focus at Z')
    finally:
        panel.close()
