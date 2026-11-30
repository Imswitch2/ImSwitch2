"""Focus Lock panel: hold/relock controls, live confidence and failed test."""
import dataclasses

import numpy as np

from imswitch.imcontrol.model import focus_lock_quality as flq
from imswitch.imcontrol.view.widgets.FocusLockWidget import FocusLockWidget


def test_panel_shows_state_reason_and_edits_settings(qtbot):
    widget = FocusLockWidget(options=None)
    qtbot.addWidget(widget)
    emitted = []
    widget.sigRobustnessSettingsChanged.connect(emitted.append)
    widget.setRobustnessSettings(dataclasses.asdict(flq.SupervisorSettings()),
                                 dataclasses.asdict(flq.RelockLimits()), storedAvailable=False)
    assert emitted == [], 'showing the controller values does not echo them back'
    assert not widget.reengageButton.isEnabled()
    widget.relockStepEdit.setValue(0.25)
    assert emitted and emitted[-1]['maxStepUm'] == 0.25
    widget.setLockState('holding')
    widget.setLockQuality({'state': 'holding', 'confidence': 0.91, 'reasons': ['agreement'],
                           'heldFor': ['jump']})
    assert 'Holding' in widget.lockStateLabel.text()
    assert '0.910' in widget.confidenceLabel.text()
    assert 'jump' in widget.reasonLabel.text()
    assert widget.relockButton.isEnabled()
    widget.setLockState('lost')
    widget.setLockQuality({'state': 'lost', 'confidence': None, 'reasons': [],
                           'lostReason': 'relock failed: excursion limit reached'})
    assert 'excursion' in widget.reasonLabel.text()
    widget.setLockQuality({'state': 'locked', 'confidence': 0.999, 'reasons': []})
    assert not widget.relockButton.isEnabled()


# ---- layout: collapsed hold/relock section, image below the graph -----------

from qtpy import QtCore, QtWidgets


def _shown(qtbot, width=560, height=700):
    widget = FocusLockWidget(options=None)
    qtbot.addWidget(widget)
    widget.resize(width, height)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


def _settingsWidgets(widget):
    return (widget.goodFramesEdit, widget.holdTimeoutEdit, widget.badFramesEdit,
            widget.maxJumpEdit, widget.holdOnImageBox, widget.relockStepEdit,
            widget.relockExcursionEdit, widget.relockTolEdit, widget.relockTimeoutEdit,
            widget.searchBox, widget.searchRangeEdit, widget.reengageButton)


def test_hold_and_relock_settings_are_collapsed_by_default(qtbot):
    widget = _shown(qtbot)
    assert not widget.robustnessToggle.isChecked()
    assert widget.robustnessToggle.arrowType() == QtCore.Qt.RightArrow
    for control in _settingsWidgets(widget):
        assert not control.isVisible()
    # What the operator needs at a glance stays.
    for control in (widget.lockButton, widget.lockStateLabel, widget.confidenceLabel,
                    widget.relockButton, widget.robustnessToggle):
        assert control.isVisible()


def test_toggle_shows_and_hides_the_settings(qtbot):
    widget = _shown(qtbot)
    widget.robustnessToggle.click()
    assert widget.robustnessExpanded()
    assert widget.robustnessToggle.arrowType() == QtCore.Qt.DownArrow
    for control in _settingsWidgets(widget):
        assert control.isVisible()
    widget.robustnessToggle.click()
    assert not widget.robustnessExpanded()
    for control in _settingsWidgets(widget):
        assert not control.isVisible()


def test_relock_and_reason_visible_when_lost_or_holding_while_collapsed(qtbot):
    widget = _shown(qtbot)
    assert widget.reasonLabel.text() == ''
    widget.setLockState('holding')
    widget.setLockQuality({'state': 'holding', 'confidence': 0.4, 'reasons': ['jump']})
    assert not widget.robustnessExpanded()
    assert widget.relockButton.isVisible() and widget.relockButton.isEnabled()
    assert widget.reasonLabel.isVisible() and 'jump' in widget.reasonLabel.text()
    widget.setLockState('lost')
    widget.setLockQuality({'state': 'lost', 'confidence': None, 'reasons': [],
                           'lostReason': 'relock failed'})
    assert widget.relockButton.isVisible() and widget.relockButton.isEnabled()
    assert widget.reasonLabel.isVisible() and 'relock failed' in widget.reasonLabel.text()
    assert widget.lockStateLabel.isVisible() and 'Lost' in widget.lockStateLabel.text()


def test_image_is_below_the_graph_in_a_resizable_vertical_splitter(qtbot):
    widget = _shown(qtbot)
    splitter = widget.plotSplitter
    assert splitter.orientation() == QtCore.Qt.Vertical
    assert splitter.widget(1) is widget.webcamGraph
    assert splitter.widget(0).isAncestorOf(widget.focusLockGraph)
    graphBottom = widget.focusLockGraph.mapTo(widget, QtCore.QPoint(0, widget.focusLockGraph.height())).y()
    imageTop = widget.webcamGraph.mapTo(widget, QtCore.QPoint(0, 0)).y()
    assert graphBottom <= imageTop
    # Both use the full width of the panel (not a strip beside each other).
    assert widget.webcamGraph.width() >= widget.width() * 0.9
    assert widget.focusLockGraph.width() >= widget.width() * 0.9
    # Both can be dragged, and neither can be squeezed away.
    assert not splitter.childrenCollapsible()
    top, bottom = splitter.sizes()
    splitter.setSizes([top + 40, bottom - 40])
    assert splitter.sizes()[1] == bottom - 40
    splitter.setSizes([10, 10000])
    assert widget.focusLockGraph.height() >= widget.focusLockGraph.minimumHeight()
    splitter.setSizes([10000, 10])
    assert widget.webcamGraph.height() >= widget.webcamGraph.minimumHeight()


def test_panel_fits_a_narrow_dock_without_horizontal_scrolling(qtbot):
    widget = _shown(qtbot, 420, 900)
    assert widget.minimumSizeHint().width() <= 420
    assert not [bar for bar in widget.findChildren(QtWidgets.QScrollBar)
                if bar.isVisible()]
    widget.robustnessToggle.click()
    assert widget.minimumSizeHint().width() <= 420


def test_image_keeps_aspect_and_fills_its_area(qtbot):
    widget = _shown(qtbot, 420, 900)
    widget.camImg.setImage(np.random.rand(640, 480))   # 640 wide, 480 high frame
    qtbot.wait(50)
    rect = widget.vb.viewRect()
    assert rect.width() > 0 and rect.height() > 0
    # Aspect locked: view rect has the shape of the widget area it is drawn in.
    area = widget.vb.screenGeometry()
    assert abs(rect.width() / rect.height() - area.width() / area.height()) < 0.05
    # No large empty margin: the frame covers most of the view along its limiting axis.
    assert rect.width() <= 640 * 1.1 or rect.height() <= 480 * 1.1


def test_new_hold_controls_are_in_the_collapsed_box_with_their_defaults(qtbot):
    widget = _shown(qtbot, 420, 900)
    for control in (widget.badFramesEdit, widget.maxJumpEdit, widget.holdOnImageBox):
        assert not control.isVisible()
        assert widget.robustnessBox.isAncestorOf(control)
    assert widget.holdOnImageBox.text() == 'Also hold when the image changes'
    widget.setRobustnessSettings(dataclasses.asdict(flq.SupervisorSettings()),
                                 dataclasses.asdict(flq.RelockLimits()), calibrated=True)
    assert widget.badFramesEdit.value() == 2
    assert widget.maxJumpEdit.value() == 1.0 and widget.maxJumpEdit.suffix() == ' µm'
    assert not widget.holdOnImageBox.isChecked()
    assert 'larger than this' in widget.maxJumpEdit.toolTip()
    assert not hasattr(widget, 'learnBox')
    widget.robustnessToggle.click()
    for control in (widget.badFramesEdit, widget.maxJumpEdit, widget.holdOnImageBox):
        assert control.isVisible()
    assert widget.minimumSizeHint().width() <= 420


def test_max_jump_is_in_px_without_a_calibration_and_switches(qtbot):
    widget = _shown(qtbot)
    emitted = []
    widget.sigRobustnessSettingsChanged.connect(emitted.append)
    hold = dataclasses.asdict(flq.SupervisorSettings())
    limits = dataclasses.asdict(flq.RelockLimits())
    widget.setRobustnessSettings(hold, limits, calibrated=False)
    assert widget.maxJumpEdit.suffix() == ' px' and widget.maxJumpEdit.value() == 5.0
    assert 'no calibration' in widget.maxJumpEdit.toolTip()
    widget.maxJumpEdit.setValue(8.0)
    assert emitted[-1]['maxJumpPx'] == 8.0 and emitted[-1]['maxJumpUm'] == 1.0
    widget.setRobustnessSettings(dict(hold, maxJumpPx=8.0), limits, calibrated=True)
    assert widget.maxJumpEdit.suffix() == ' µm' and widget.maxJumpEdit.value() == 1.0
    widget.maxJumpEdit.setValue(0.5)
    assert emitted[-1]['maxJumpUm'] == 0.5 and emitted[-1]['maxJumpPx'] == 8.0


def test_new_hold_settings_round_trip_to_the_controller(qtbot, monkeypatch):
    from .focus_lock_sim import Rig
    rig = Rig(monkeypatch)                              # calibrated: 10 px per µm
    ctrl = rig.ctrl
    widget = _shown(qtbot)
    ctrl._widget = widget
    # (the controller double has no QObject base: connect through a plain function)
    relay = lambda values: ctrl._onRobustnessSettingsEdited(values)    # noqa: E731
    widget.sigRobustnessSettingsChanged.connect(relay)
    try:
        _roundTrip(ctrl, widget)
    finally:                      # no reference cycle between the double and the panel
        widget.sigRobustnessSettingsChanged.disconnect(relay)
        ctrl.__dict__.pop('_widget', None)


def _roundTrip(ctrl, widget):
    ctrl._syncRobustnessControls()
    assert widget.maxJumpEdit.suffix() == ' µm'
    widget.badFramesEdit.setValue(4)
    widget.maxJumpEdit.setValue(0.4)
    widget.holdOnImageBox.setChecked(True)
    settings = ctrl._lockEngine().supervisorSettings
    assert (settings.badFramesToHold, settings.maxJumpUm, settings.holdOnImageChange) == (4, 0.4, True)
    assert ctrl._lockEngine().thresholds.maxJumpPx == 4.0       # 0.4 µm x 10 px/µm
    # the controller's values come back to the panel unchanged
    ctrl._syncRobustnessControls()
    assert widget.badFramesEdit.value() == 4 and widget.holdOnImageBox.isChecked()
    # removing the calibration switches the panel to px
    ctrl._lockEngine().pxPerUm = None
    ctrl._syncRobustnessControls()
    assert widget.maxJumpEdit.suffix() == ' px'
    widget.maxJumpEdit.setValue(7.0)
    assert ctrl._lockEngine().thresholds.maxJumpPx == 7.0
    assert settings.maxJumpUm == 0.4
    # the scripting call carries the same settings
    ctrl.setFocusLockHoldSettings(5, 5.0, 3, 2.0, False, 9.0)
    assert (settings.badFramesToHold, settings.maxJumpUm, settings.maxJumpPx) == (3, 2.0, 9.0)


def test_the_control_layout_does_not_flip_at_its_threshold():
    """A single width threshold let the panel alternate between its two
    layouts for ever when the change of height toggled a scroll bar (whose
    width moved it back across the threshold): the window stopped responding."""
    from types import SimpleNamespace
    import importlib
    module = importlib.import_module('imswitch.imcontrol.view.widgets.FocusLockWidget')

    wants = module.FocusLockWidget._wantsWideControls
    threshold, margin = module._WIDE_WIDTH, module._WIDE_HYSTERESIS
    assert margin >= 30                                   # wider than a scroll bar

    panel = SimpleNamespace(_controlsWide=None)
    assert wants(panel, threshold) and not wants(panel, threshold - 1)   # first layout

    panel._controlsWide = False                           # narrow: needs clearly more
    assert not wants(panel, threshold + margin - 1)
    assert wants(panel, threshold + margin)
    panel._controlsWide = True                            # wide: gives up clearly less
    assert wants(panel, threshold - margin)
    assert not wants(panel, threshold - margin - 1)

    # A scroll bar's worth of width, back and forth, changes nothing either way.
    for start in (False, True):
        panel._controlsWide = start
        for width in (threshold + 8, threshold - 8) * 3:
            panel._controlsWide = wants(panel, width)
            assert panel._controlsWide is start
