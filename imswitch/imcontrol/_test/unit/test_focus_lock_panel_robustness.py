"""Focus Lock panel: hold/relock controls, live confidence and failed test."""
import dataclasses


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



def _shown(qtbot, width=560, height=700):
    widget = FocusLockWidget(options=None)
    qtbot.addWidget(widget)
    widget.resize(width, height)
    widget.show()
    qtbot.waitExposed(widget)
    return widget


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
