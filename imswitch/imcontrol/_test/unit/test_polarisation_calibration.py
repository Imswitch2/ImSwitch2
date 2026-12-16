"""Polarisation calibration: run file → fitted model → plate angles for a state."""
import math

import numpy as np
import pytest

from imswitch.imcommon.algorithms.polarisation import (
    TwoPlateModel, angular_distance_deg, direction_from_angles, fit_two_plate_model,
    model_directions, solve_angles)
from imswitch.imcontrol.model.calibrations.polarisation import (
    PolarisationCalibration, PolarisationCalibrationError, PolarisationCalibrationStore)
from imswitch.imcontrol.model.measurement.demo import DEMO_MODEL, run_demo
from imswitch.imcontrol.model.resources import ResourceRegistry, set_resource_registry


@pytest.fixture(autouse=True)
def registry():
    previous = set_resource_registry(ResourceRegistry())
    yield
    set_resource_registry(previous)


def test_fit_recovers_a_model_with_mount_offsets():
    truth = TwoPlateModel(offset1_deg=17.0, offset2_deg=-33.0,
                          input_stokes=(1.0, 0.98, 0.2, 0.0))
    rng = np.random.default_rng(1)
    a1, a2 = rng.uniform(0, 180, 200), rng.uniform(0, 180, 200)
    d = model_directions(truth, a1, a2)
    fit = fit_two_plate_model(a1, a2, d)
    assert fit.rms_deg < 0.1


def test_solve_angles_reaches_a_state_the_model_can_make():
    model = TwoPlateModel(offset1_deg=5.0, offset2_deg=8.0)
    target = direction_from_angles(math.radians(30), math.radians(20))
    sol = solve_angles(model, target)
    assert sol.predicted_error_deg < 0.2
    got = model_directions(model, sol.angle1_deg, sol.angle2_deg)[0]
    assert angular_distance_deg(got, target) < 0.2


@pytest.fixture(scope='module')
def demo_calibration(tmp_path_factory):
    previous = set_resource_registry(ResourceRegistry())
    try:
        report = run_demo(tmp_path_factory.mktemp('run'), hwp_step_deg=7.5,
                          qwp_step_deg=15.0, samples=2, noise_deg=0.2)
    finally:
        set_resource_registry(previous)
    return PolarisationCalibration.from_run_file(report.run_file)


def test_calibration_from_a_run_predicts_the_mock_polarimeter(demo_calibration):
    cal = demo_calibration
    assert cal.fit_rms_deg < 1.0
    assert cal.wavelength_nm == 633.0
    for psi, chi in [(0, 0), (45, 0), (-30, 15), (0, 45), (60, -20)]:
        req = cal.angles_for(psi, chi)
        a = [req.angles[c] for c in cal.controls]
        # what the real (mock) optics make at these angles
        first, second = (a[1], a[0]) if cal.swapped else (a[0], a[1])
        truth_model = DEMO_MODEL
        # demo: controls are [hwp, qwp]; plate 1 in the beam is the qwp
        qwp, hwp = req.angles['qwp'], req.angles['hwp']
        out = model_directions(truth_model, qwp, hwp)[0]
        want = direction_from_angles(math.radians(psi), math.radians(chi))
        assert angular_distance_deg(out, want) < 2.0, (psi, chi)


def test_a_request_outside_the_ellipticity_range_is_refused(demo_calibration):
    with pytest.raises(PolarisationCalibrationError):
        demo_calibration.angles_for(0, 60)


def test_store_round_trip(demo_calibration, tmp_path):
    store = PolarisationCalibrationStore(tmp_path)
    store.add(demo_calibration)
    back = store.get(demo_calibration.id)
    assert back.controls == demo_calibration.controls
    assert back.angles_for(10, 5).angles == demo_calibration.angles_for(10, 5).angles


def test_too_few_points_refused(tmp_path):
    from imswitch.imcontrol.model.measurement.demo import run_demo as rd
    report = rd(tmp_path, hwp_step_deg=45.0, qwp_step_deg=90.0, samples=1)  # 2x2 = 4 points
    with pytest.raises(PolarisationCalibrationError):
        PolarisationCalibration.from_run_file(report.run_file)


# ----------------------------------------- the whole loop through the scripting API
def _api_with_mock_rig(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from imswitch.imcontrol._test.unit.test_device_lifecycle import _master
    from imswitch.imcontrol._test.unit.test_instrument_managers import (
        _elliptec_mocks, _instrumentsController)
    from imswitch.imcontrol.model.managers.InstrumentsManager import InstrumentsManager
    from imswitch.imcontrol.model.SetupInfo import InstrumentInfo
    from imswitch.imcontrol.model import calibrations

    rotators = _elliptec_mocks(monkeypatch)
    master = _master()
    master.rotatorsManager = rotators
    master.instrumentsManager = InstrumentsManager(
        {'pax': InstrumentInfo(managerName='MockPAXManager', transient=False,
                               connectOnStartup=True,
                               managerProperties={'plate1Rotator': 'qwp', 'plate2Rotator': 'hwp',
                                                  'noiseDeg': 0.1})},
        rotatorsManager=rotators)
    for manager in master.instrumentsManager.values() if hasattr(
            master.instrumentsManager, 'values') else dict(master.instrumentsManager).values():
        manager.session.connect() if not manager.connected else None
    api = _instrumentsController(master)
    store_root = tmp_path / 'calibrations'
    monkeypatch.setattr(
        'imswitch.imcontrol.model.calibrations.store.default_store_root', lambda: store_root)
    return api, rotators


def test_measure_then_ask_for_a_state_and_the_polarimeter_agrees(monkeypatch, tmp_path):
    api, rotators = _api_with_mock_rig(monkeypatch, tmp_path)
    info = api.measurePolarisationCalibration(
        ['qwp', 'hwp'], 'pax', angle_step_deg=15.0, samples_per_point=2, settle_s=0.0,
        allow_unverified_timing=True, allow_simulated=True)
    assert info['fit_rms_deg'] < 1.5
    assert [c['id'] for c in api.getPolarisationCalibrations()] == [info['id']]
    for psi, chi in [(0, 0), (45, 0), (-20, 25), (0, 45)]:
        result = api.setPolarisation(info['id'], psi, chi, polarimeter='pax')
        assert result['measured']['distance_deg'] < 4.0, (psi, chi, result)
    with pytest.raises(PolarisationCalibrationError):
        api.setPolarisation(info['id'], 0, 70)


# ---------------------------------------------- the Measure calibration window
def test_window_measures_then_sets_a_polarisation(qtbot, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)
    from imswitch.imcontrol.view.widgets.CalibrationRunWidget import CalibrationRunWidget

    api, rotators = _api_with_mock_rig(monkeypatch, tmp_path)
    api._master.rotatorsManager = rotators
    widget = CalibrationRunWidget(None)
    qtbot.addWidget(widget)
    controller = CalibrationRunController(
        None, SimpleNamespace(sharedAttrs={}), api._master, widget=widget, factory=None,
        moduleCommChannel=None, instrumentsController=api)
    assert widget.polarimeterCombo.currentText() == 'pax'
    assert widget.rotator1Combo.currentText() != widget.rotator2Combo.currentText()
    widget.rotator1Combo.setCurrentText('qwp')
    widget.rotator2Combo.setCurrentText('hwp')
    widget.stepSpin.setValue(15.0)
    widget.samplesSpin.setValue(2)
    widget.unverifiedCheck.setChecked(True)
    widget.simulatedCheck.setChecked(True)
    widget.polStartButton.click()
    assert not widget.polStartButton.isEnabled() and widget.stopButton.isEnabled()
    qtbot.waitUntil(lambda: widget.polStartButton.isEnabled(), timeout=60000)
    assert widget.statusLabel.text().startswith('Saved:'), widget.statusLabel.text()
    assert widget.calibrationCombo.count() == 1
    widget.azimuthSpin.setValue(30.0)
    widget.ellipticitySpin.setValue(10.0)
    widget.setPolButton.click()
    qtbot.waitUntil(lambda: widget.setPolButton.isEnabled(), timeout=30000)
    assert 'Polarimeter reads' in widget.statusLabel.text(), widget.statusLabel.text()
    widget.azimuthSpin.setValue(0.0)
    widget.ellipticitySpin.setValue(45.0)
    controller.setPolarisation(widget.calibrationCombo.currentData(), 0.0, 45.0)
    qtbot.waitUntil(lambda: widget.setPolButton.isEnabled(), timeout=30000)
    assert not widget.statusLabel.text().startswith('Setting polarisation failed')


def test_window_stop_ends_the_measurement_early(qtbot, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)
    from imswitch.imcontrol.view.widgets.CalibrationRunWidget import CalibrationRunWidget

    api, rotators = _api_with_mock_rig(monkeypatch, tmp_path)
    widget = CalibrationRunWidget(None)
    qtbot.addWidget(widget)
    controller = CalibrationRunController(
        None, SimpleNamespace(sharedAttrs={}), api._master, widget=widget, factory=None,
        moduleCommChannel=None, instrumentsController=api)
    widget.rotator1Combo.setCurrentText('qwp')
    widget.rotator2Combo.setCurrentText('hwp')
    widget.stepSpin.setValue(10.0)
    widget.unverifiedCheck.setChecked(True)
    widget.simulatedCheck.setChecked(True)
    widget.polStartButton.click()
    qtbot.waitUntil(lambda: widget.progress.value() >= 3, timeout=30000)
    widget.stopButton.click()
    qtbot.waitUntil(lambda: widget.polStartButton.isEnabled(), timeout=60000)
    assert widget.progress.value() < 324
    assert 'stopped early' in widget.statusLabel.text() or 'failed' in widget.statusLabel.text()
