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
    assert widget.relockCorrelationEdit.value() == 0.7
    widget.relockCorrelationEdit.setValue(0.0)
    assert emitted[-1]['minCorrelation'] == 0.0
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
            widget.relockCorrelationEdit, widget.searchBox, widget.searchRangeEdit,
            widget.reengageButton)


def _setupOnceWidgets(widget):
    return (widget.calibFromEdit, widget.calibToEdit, widget.focusCalibButton,
            widget.calibCurveButton, widget.calibrationDisplay, widget.twoFociBox)


def test_set_up_once_controls_are_behind_the_gear_not_on_the_main_panel(qtbot):
    widget = _shown(qtbot)
    # (deliberate change: there is no "Hold and relock" toggle on the main panel any more)
    assert not hasattr(widget, 'robustnessToggle')
    assert not widget.settingsDialog.isVisible() and not widget.robustnessExpanded()
    for control in _settingsWidgets(widget) + _setupOnceWidgets(widget):
        assert not control.isVisible()
        assert widget.settingsDialog.isAncestorOf(control)
    # What the operator needs while running stays.
    for control in (widget.lockButton, widget.cameraAcqButton, widget.focusActuatorButton,
                    widget.lockStateLabel, widget.confidenceLabel, widget.relockButton,
                    widget.kpEdit, widget.kiEdit, widget.ScanBlock,
                    widget.calibrationSummaryLabel, widget.focusLockGraph, widget.webcamGraph):
        assert control.isVisible()
        assert not widget.settingsDialog.isAncestorOf(control)


def test_the_gear_opens_one_settings_window_with_four_groups(qtbot):
    widget = _shown(qtbot)
    widget.focusActuatorButton.click()
    assert widget.settingsDialog.isVisible() and widget.robustnessExpanded()
    assert not widget.settingsDialog.isModal()
    for control in _settingsWidgets(widget) + _setupOnceWidgets(widget):
        assert control.isVisible()
    groups = {box.title(): box for box in widget.settingsDialog.findChildren(QtWidgets.QGroupBox)}
    assert set(groups) == {'Calibration', 'Hold and relock', 'Planned recovery (experimental)', 'Options'}
    for control in (widget.calibFromEdit, widget.calibToEdit, widget.focusCalibButton,
                    widget.calibCurveButton, widget.calibrationDisplay):
        assert groups['Calibration'].isAncestorOf(control)
    for control in _settingsWidgets(widget):
        assert groups['Hold and relock'].isAncestorOf(control)
    for control in (widget.recoveryBox, widget.recoveryAutoBox, widget.recoveryStepEdit,
                    widget.recoveryMaxStepsEdit, widget.recoveryMaxAttemptsEdit,
                    widget.recoveryToleranceEdit):
        assert groups['Planned recovery (experimental)'].isAncestorOf(control)
    assert groups['Options'].isAncestorOf(widget.twoFociBox)
    # the gear's old menu entry is a button of the Options group and still triggers the action
    fired = []
    widget.changeFocusActuatorAction.triggered.connect(lambda *_: fired.append(1))
    widget.changeFocusActuatorButton.click()
    assert fired and groups['Options'].isAncestorOf(widget.changeFocusActuatorButton)
    widget.focusActuatorButton.click()                  # the gear toggles
    assert not widget.settingsDialog.isVisible()
    widget.setRobustnessExpanded(True)
    assert widget.robustnessExpanded() and widget.reengageButton.isVisible()
    widget.setRobustnessExpanded(False)
    assert not widget.robustnessExpanded()
    widget.settingsDialog.close()


def test_the_settings_window_keeps_icons_on_its_buttons(qtbot):
    widget = _shown(qtbot)
    for button in (widget.lockButton, widget.cameraAcqButton, widget.focusCalibButton,
                   widget.calibCurveButton):
        assert not button.icon().isNull(), button.text()


def test_the_main_panel_says_whether_there_is_a_calibration(qtbot):
    widget = _shown(qtbot)
    assert widget.calibrationSummaryLabel.text() == 'No calibration'
    widget.setCalibrationSlope(-20.0)
    assert widget.calibrationSummaryLabel.text() == 'Calibrated: 20 px/µm'
    for bad in (None, 0.0, float('nan'), 1e-9):
        widget.setCalibrationSlope(bad)
        assert widget.calibrationSummaryLabel.text() == 'No calibration'


def test_relock_and_reason_visible_when_lost_or_holding_with_settings_closed(qtbot):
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
    widget.focusActuatorButton.click()
    assert widget.minimumSizeHint().width() <= 420
    widget.settingsDialog.close()


def test_the_panel_is_no_wider_than_before_at_any_layout(qtbot):
    """Before this change the narrow layout needed 335 px and the wide one 510 px."""
    narrow = _shown(qtbot, 420, 900)
    wide = _shown(qtbot, 700, 500)
    assert narrow.minimumSizeHint().width() <= 335
    assert wide.minimumSizeHint().width() <= 510
    assert not [bar for bar in wide.findChildren(QtWidgets.QScrollBar)
                if bar.isVisible() and bar.orientation() == QtCore.Qt.Horizontal
                and not wide.settingsDialog.isAncestorOf(bar)]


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


def test_new_hold_controls_are_in_the_settings_window_with_their_defaults(qtbot):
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
    widget.focusActuatorButton.click()
    for control in (widget.badFramesEdit, widget.maxJumpEdit, widget.holdOnImageBox):
        assert control.isVisible()
    assert widget.minimumSizeHint().width() <= 420
    widget.settingsDialog.close()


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
    widget.relockCorrelationEdit.setValue(0.0)
    assert ctrl._lockEngine().limits.minCorrelation == 0.0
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


def test_actuator_position_row_stays_visible_and_fits_narrow_dock(qtbot):
    widget = _shown(qtbot, 420, 900)
    assert widget.actuatorPositionLabel.isVisible()
    assert widget.actuatorResetButton.isVisible()
    assert not widget.actuatorResetButton.isEnabled()
    widget.setActuatorPosition('FocusPiezoDAC', 'Z', 12.345)
    assert 'FocusPiezoDAC (Z)' in widget.actuatorPositionLabel.text()
    assert '12.35 µm' in widget.actuatorPositionLabel.text()
    widget.setActuatorResetState(10., None)
    assert widget.actuatorResetButton.isEnabled()
    assert '10.00 µm' in widget.actuatorResetButton.toolTip()
    widget.setActuatorResetState(10., 'Unlock focus first.')
    assert not widget.actuatorResetButton.isEnabled()
    assert widget.actuatorResetButton.toolTip() == 'Unlock focus first.'
    widget.setActuatorPosition('LongFocusActuatorNameForNarrowDock', 'Z', None)
    assert widget.minimumSizeHint().width() <= 335


def test_directed_recovery_settings_are_editable_and_sync_without_echo(qtbot):
    widget = FocusLockWidget(options=None)
    qtbot.addWidget(widget)
    emitted = []
    widget.sigRobustnessSettingsChanged.connect(emitted.append)
    hold = dataclasses.asdict(flq.SupervisorSettings())
    limits = dataclasses.asdict(flq.RelockLimits())
    widget.setRobustnessSettings(hold, limits)
    assert not emitted and not widget.recoveryBox.isChecked()
    assert not widget.recoveryStepEdit.isEnabled()
    assert not widget.recoveryAutoBox.isEnabled()
    assert widget.recoveryToleranceEdit.value() == 10.
    widget.recoveryBox.setChecked(True)
    widget.recoveryStepEdit.setValue(.25)
    widget.recoveryMaxStepsEdit.setValue(12)
    assert widget.recoveryMaxAttemptsEdit.value() == 3
    widget.recoveryMaxAttemptsEdit.setValue(4)
    widget.recoveryToleranceEdit.setValue(15.)
    widget.recoveryAutoBox.setChecked(True)
    assert emitted[-1]['recoveryEnabled']
    assert emitted[-1]['recoveryStepUm'] == .25
    assert emitted[-1]['recoveryMaxSteps'] == 12
    assert emitted[-1]['recoveryMaxAttempts'] == 4
    assert emitted[-1]['recoveryTolerancePercent'] == 15.
    assert emitted[-1]['recoveryAutoAfterHold']
    emitted.clear()
    widget.setRobustnessSettings(hold, dict(limits, recoveryEnabled=True,
                                           recoveryStepUm=.4, recoveryMaxSteps=6, recoveryMaxAttempts=2))
    assert not emitted and widget.recoveryStepEdit.value() == .4
    assert widget.recoveryMaxStepsEdit.value() == 6
    assert widget.recoveryMaxAttemptsEdit.value() == 2
    assert widget.recoveryToleranceEdit.value() == 10.
    assert not widget.recoveryAutoBox.isChecked()


def test_clear_lock_is_available_only_when_holding_or_lost(qtbot):
    widget = _shown(qtbot, 420, 900)
    assert widget.clearLockButton.isVisible()
    assert not widget.settingsDialog.isAncestorOf(widget.clearLockButton)
    for state in ('unlocked', 'locked', 'holding', 'lost', 'paused', 'relocking',
                  'suspended', 'reacquiring', 'reacquire-failed', 'unlocked'):
        widget.setLockState(state)
        assert widget.clearLockButton.isEnabled() == (state in ('holding', 'lost'))
    assert widget.minimumSizeHint().width() <= 335
