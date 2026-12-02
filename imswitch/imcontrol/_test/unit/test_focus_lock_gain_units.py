"""Focus Lock panel: kp/ki shown with a unit, normalised with a calibration.

The loop keeps the gains it always had (``PI(setPoint, 0.001, kp, ki)``: the boxes'
numbers are nm/px and nm/px per update); only the panel's presentation changes."""
import math

import pytest

from imswitch.imcontrol.model import focus_lock_quality as flq
from imswitch.imcontrol.view.widgets.FocusLockWidget import FocusLockWidget


def _controller_module():
    # Imported on use, not at collection: focus_lock_sim reads the module from the lazy
    # package and must not find it already replaced by the class.
    import importlib
    return importlib.import_module(
        'imswitch.imcontrol.controller.controllers.FocusLockController')


def _panel(qtbot):
    widget = FocusLockWidget(options=None)
    qtbot.addWidget(widget)
    return widget


def test_pi_gain_scale_is_what_the_pi_is_built_with():
    PI = _controller_module().PI
    pi = PI(0.0, flq.PI_GAIN_SCALE, 20.0, 5.0, nominalDt=0.1)
    assert pi.kp == pytest.approx(0.020) and pi.ki == pytest.approx(0.005)   # µm per px
    # kp acts on the change of the error (velocity form), ki on the error per update
    assert pi.update(-10.0, 0.1) == pytest.approx(0.020 * 10.0)               # first step
    assert pi.update(-12.0, 0.1) == pytest.approx(0.020 * 2.0 + 0.005 * 12.0)
    # ki is per nominal update: a tick twice as late integrates twice as much
    late = PI(0.0, flq.PI_GAIN_SCALE, 0.0, 5.0, nominalDt=0.1)
    late.update(-10.0, 0.1)
    assert late.update(-10.0, 0.2) == pytest.approx(2 * 0.005 * 10.0)


@pytest.mark.parametrize('slope', [20.0, -20.0, 0.37, -7.5])
def test_conversion_round_trips_for_both_signs(slope):
    for gain in (-50.0, -1.0, 0.0, 0.5, 20.0, 1e3):
        shown = flq.gain_to_display(gain, slope)
        assert shown == pytest.approx(gain * 0.001 * slope)
        assert flq.gain_from_display(shown, slope) == pytest.approx(gain)
    # a gain with the calibration's sign shows positive, the opposite sign negative
    assert flq.gain_to_display(20.0 * math.copysign(1, slope), slope) > 0
    assert flq.gain_to_display(-20.0 * math.copysign(1, slope), slope) < 0
    assert not flq.gain_points_away(20.0 * math.copysign(1, slope), slope)
    assert flq.gain_points_away(-20.0 * math.copysign(1, slope), slope)


@pytest.mark.parametrize('slope', [None, 0.0, float('nan'), 1e-9])
def test_no_calibration_means_no_conversion(slope):
    assert flq.gain_to_display(-5.0, slope) == -5.0
    assert flq.gain_from_display(-5.0, slope) == -5.0
    assert not flq.gain_points_away(-5.0, slope)


def test_units_without_and_with_a_calibration(qtbot):
    widget = _panel(qtbot)
    widget.setKp(25.0)
    widget.setKi(-0.1)
    assert widget.kpUnitLabel.text() == 'nm/px'
    assert widget.kiUnitLabel.text() == 'nm/(px·update)'
    assert widget.kpEdit.text() == '25' and widget.kiEdit.text() == '-0.1'     # signed, as before
    widget.setCalibrationSlope(10.0)
    assert 'error' in widget.kpUnitLabel.text() and 'update' in widget.kiUnitLabel.text()
    assert '1 = correct the whole measured error at once' in widget.kpEdit.toolTip()
    assert float(widget.kpEdit.text()) == pytest.approx(0.25)
    widget.setCalibrationSlope(None)
    assert widget.kpUnitLabel.text() == 'nm/px' and widget.kpEdit.text() == '25'


@pytest.mark.parametrize('slope', [10.0, -10.0])
def test_making_or_removing_a_calibration_does_not_change_the_internal_gains(qtbot, slope):
    widget = _panel(qtbot)
    widget.setKp(25.0)
    widget.setKi(1.0 / 3.0)
    unlocked = []
    widget.kpEdit.textChanged.connect(lambda *_: unlocked.append('kp'))   # what the controller does
    widget.kiEdit.textChanged.connect(lambda *_: unlocked.append('ki'))
    before = widget.internalGains()
    for _ in range(3):
        widget.setCalibrationSlope(slope)
        assert widget.internalGains() == before            # exact, not rounded by the boxes
        widget.setCalibrationSlope(None)
        assert widget.internalGains() == before
    assert unlocked == [], 'a new calibration is not an edit: it must not drop a lock'


@pytest.mark.parametrize('slope', [10.0, -10.0])
def test_an_edit_of_a_calibrated_box_reaches_the_loop_in_internal_units(qtbot, slope):
    widget = _panel(qtbot)
    widget.setKp(1.0)
    widget.setKi(0.0)
    widget.setCalibrationSlope(slope)
    widget.kpEdit.setText('0.5')            # half the measured error, whatever the sign
    widget.kiEdit.setText('0.05')
    kp, ki = widget.internalGains()
    assert kp == pytest.approx(0.5 / (0.001 * slope)) and ki == pytest.approx(0.05 / (0.001 * slope))
    assert math.copysign(1, kp) == math.copysign(1, slope)     # the loop's sign follows the calibration
    assert 'WRONG' not in widget.kpEdit.toolTip()
    widget.setCalibrationSlope(None)         # the same loop in its own units
    assert widget.kpEdit.text() == f'{kp:.6g}'
    assert widget.internalGains() == (kp, ki)
    widget.kpEdit.setText('not a number')
    with pytest.raises(ValueError):
        widget.internalGains()


def test_a_wrong_signed_loop_is_shown_as_such_and_not_flipped(qtbot):
    widget = _panel(qtbot)
    widget.setKp(25.0)                          # pushes with + : right for a positive slope
    widget.setKi(0.0)
    widget.setCalibrationSlope(-10.0)           # the calibration says the loop needs −
    assert float(widget.kpEdit.text()) < 0
    assert widget.kpEdit.property('wrongSign') is True
    assert 'WRONG SIGN' in widget.kpEdit.toolTip() and 'red' in widget.kpEdit.styleSheet()
    assert not widget.kiEdit.property('wrongSign')            # zero is not wrong
    assert widget.internalGains() == (25.0, 0.0)                   # untouched
    widget.setCalibrationSlope(10.0)
    assert float(widget.kpEdit.text()) > 0 and widget.kpEdit.styleSheet() == ''
    # typing the right sign clears the mark
    widget.setCalibrationSlope(-10.0)
    widget.kpEdit.setText('0.3')
    assert not widget.kpEdit.property('wrongSign') and widget.internalGains()[0] < 0


def test_the_gains_the_setup_file_gives_survive_a_state_round_trip(qtbot):
    """Gains are not part of the saved lock state (the setup file's piKp/piKi seed the
    boxes at start), and the saved calibration is what turns the display on: a state
    saved and loaded again gives the same internal gains with and without one."""
    engine = flq.FocusLockEngine()
    engine.pxPerUm = -12.0
    state = engine.toState({})
    assert 'kp' not in state and 'ki' not in state
    for stored in (state, dict(state, pxPerUm=None)):
        again = flq.FocusLockEngine()
        again.applyStoredSettings(stored)
        widget = _panel(qtbot)
        widget.setKp(-5.0)
        widget.setKi(-0.1)
        widget.setCalibrationSlope(engine.pxPerUm if stored.get('pxPerUm') else None)
        assert widget.internalGains() == (-5.0, -0.1)


def test_the_controller_reads_internal_gains_from_the_panel(qtbot):
    widget = _panel(qtbot)
    widget.setKp(25.0)
    widget.setKi(2.0)
    widget.setCalibrationSlope(-8.0)
    widget.kpEdit.setText('0.4')
    ctrl = _controller_module().FocusLockController.__new__(
        _controller_module().FocusLockController)
    kp, ki = ctrl._panelGains(widget)
    assert (kp, ki) == widget.internalGains() and kp == pytest.approx(0.4 / (0.001 * -8.0))
    # a plain double with text boxes (older tests, scripts) is read as before
    from types import SimpleNamespace
    box = SimpleNamespace(kpEdit=SimpleNamespace(text=lambda: '3'),
                          kiEdit=SimpleNamespace(text=lambda: '0.5'))
    assert ctrl._panelGains(box) == (3.0, 0.5)


def test_a_lock_started_from_a_calibrated_box_builds_the_pi_with_internal_gains(qtbot, monkeypatch):
    from .focus_lock_sim import Rig
    rig = Rig(monkeypatch)                                  # calibrated: +10 px per µm
    ctrl = rig.ctrl
    widget = _panel(qtbot)
    ctrl._widget = widget
    try:
        widget.setKp(20.0)
        widget.setKi(20.0)
        ctrl._syncRobustnessControls()                      # the panel learns the slope
        assert widget.calibrationSlope() == 10.0
        widget.kpEdit.setText('0.4')                        # 40 % of the error, shown
        widget.kiEdit.setText('0.1')
        ctrl.lockFocus(0.0)
        # PI(…, 0.001, kp, ki): 0.4 / (0.001 × 10) = 40 nm/px, i.e. 0.040 µm/px
        assert ctrl.pi.kp == pytest.approx(0.040) and ctrl.pi.ki == pytest.approx(0.010)
        # 0.040 µm/px × 10 px/µm = 0.4 of the error: what the box says
        assert ctrl.pi.kp * 10.0 == pytest.approx(0.4)
        # losing the calibration does not touch the gains the loop was built with
        ctrl._lockEngine().pxPerUm = None
        ctrl._syncRobustnessControls()
        assert widget.internalGains() == pytest.approx((40.0, 10.0))
        assert widget.kpUnitLabel.text() == 'nm/px'
    finally:
        ctrl.__dict__.pop('_widget', None)


def test_programmatic_gain_defaults_do_not_emit_user_edits(qtbot):
    widget = _panel(qtbot)
    edits = []
    widget.kpEdit.textChanged.connect(edits.append)
    widget.kiEdit.textChanged.connect(edits.append)
    widget.setCalibrationSlope(-40.)
    widget.setKp(-10.)
    widget.setKi(-2.5)
    assert widget.internalGains() == (-10., -2.5)
    assert not edits
    assert 'normalized' in widget.saveGainsButton.toolTip()
    widget.setCalibrationSlope(None)
    assert 'uncalibrated' in widget.saveGainsButton.toolTip()


def test_calibration_defaults_menu_is_compact_and_synchronizes(qtbot):
    widget = _panel(qtbot)
    assert widget.calibrationBox.isAncestorOf(widget.calibrationMenuButton)
    assert not widget.settingsDialog.isAncestorOf(widget.saveGainsButton)
    assert widget.autoLoadCalibrationAction.isChecked()
    assert not widget.loadCalibrationAction.isEnabled()
    changes = []
    widget.autoLoadCalibrationAction.triggered.connect(changes.append)
    record = {'pxPerUm': -40.}
    widget.setCalibrationPreferences(record, record, None, False, 0, True)
    assert widget.saveCalibrationAction.isEnabled()
    assert widget.loadCalibrationAction.isEnabled()
    assert widget.deactivateCalibrationAction.isEnabled()
    assert not widget.autoLoadCalibrationAction.isChecked() and not changes
    assert 'no expiry' in widget.calibrationAgeAction.text()
    widget.setCalibrationPreferences(record, record, 'expired', True, 7, False)
    assert not widget.loadCalibrationAction.isEnabled()
    assert not widget.deactivateCalibrationAction.isEnabled()
    assert 'expired' in widget.savedCalibrationInfoAction.text()
