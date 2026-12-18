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


# ------------------------------------------- the Laser power tab, end to end
def test_window_measures_a_laser_power_calibration_and_stores_it(qtbot, monkeypatch, tmp_path):
    """A real NI-DAQ laser manager on a fake DAQ (the one hardware class a
    test may drive: mock lasers are refused by design) and a power meter that
    sees the light it emits, through the window."""
    from types import SimpleNamespace

    from imswitch.imcontrol._test.unit.test_device_lifecycle import _master
    from imswitch.imcontrol._test.unit.test_instrument_managers import _instrumentsController
    from imswitch.imcontrol._test.unit.test_laser_power_lut import FakeDaq, nidaq_laser
    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)
    from imswitch.imcontrol.controller.controllers.CalibrationsController import (
        CalibrationsController)
    from imswitch.imcontrol.model.calibrations import CalibrationStore
    from imswitch.imcontrol.model.managers.InstrumentsManager import InstrumentsManager
    from imswitch.imcontrol.model.managers.instruments.MockPowerMeterManager import (
        MockPowerMeterManager)
    from imswitch.imcontrol.model.measurement.mocks import MockPowerMeterDriver
    from imswitch.imcontrol.model.SetupInfo import InstrumentInfo
    from imswitch.imcontrol.view.widgets.CalibrationRunWidget import CalibrationRunWidget

    daq = FakeDaq()
    laser = nidaq_laser(daq, name='775')
    light = SimpleNamespace(emitted_w=lambda: (
        0.01 * math.sin(0.5 * math.pi * daq.voltage / 5.0) ** 2 + 2e-5) if daq.digital else 0.0)

    class LightMeter(MockPowerMeterManager):          # test only: sees the laser
        def _createDriver(self):
            return MockPowerMeterDriver([light], noise_w=1e-7)

    master = _master()
    master.lasersManager = {'775': laser}
    master.instrumentsManager = InstrumentsManager(
        {'pm1': InstrumentInfo(managerName='MockPowerMeterManager', transient=False,
                               connectOnStartup=True)})
    meter = LightMeter(InstrumentInfo(managerName='MockPowerMeterManager', transient=False,
                                      connectOnStartup=True), 'pm1')
    master.instrumentsManager._subManagers['pm1'] = meter
    if not meter.connected:
        meter.session.connect()
    api = _instrumentsController(master)
    api.__dict__['_commChannel'] = SimpleNamespace(sharedAttrs={
        ('Laser', '775', 'Value'): 1.0, ('Laser', '775', 'Enabled'): False})
    store_root = tmp_path / 'store'
    calibrations = CalibrationsController(
        None, SimpleNamespace(sharedAttrs={}), master, widget=None, factory=None,
        moduleCommChannel=None, store=CalibrationStore(store_root),
        setupFilePath=lambda: tmp_path / 'setup.json')
    widget = CalibrationRunWidget(None)
    qtbot.addWidget(widget)
    asked = []
    controller = CalibrationRunController(
        None, SimpleNamespace(sharedAttrs={}), master, widget=widget, factory=None,
        moduleCommChannel=None, instrumentsController=api, calibrationsController=calibrations,
        confirmDark=lambda: asked.append(not daq.digital) or asked[-1])
    assert widget.laserCombo.currentText() == '775' and widget.meterCombo.currentText() == 'pm1'
    assert (widget.driveMinSpin.value(), widget.driveMaxSpin.value()) == (0.0, 5.0)
    widget.drivePointsSpin.setValue(11)
    widget.laserSamplesSpin.setValue(3)
    widget.laserStartButton.click()
    qtbot.waitUntil(lambda: widget.laserStartButton.isEnabled(), timeout=60000)
    assert widget.statusLabel.text().startswith('Saved the power calibration'), \
        widget.statusLabel.text()
    assert asked == [True]                          # emission was off when asked
    assert (daq.voltage, daq.digital) == (1.0, False)       # the laser is as it was
    stored = CalibrationStore(store_root).list()
    assert len(stored) == 1
    assert stored[0].record.device.name == '775'


def test_window_opens_with_a_laser_that_has_no_value_range(qtbot):
    """A Micro-Manager (or on/off) laser has no valueRangeMin/Max: the window
    still opens and leaves the drive fields for the user."""
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)
    from imswitch.imcontrol.view.widgets.CalibrationRunWidget import CalibrationRunWidget

    widget = CalibrationRunWidget(None)
    qtbot.addWidget(widget)
    widget.driveMinSpin.setValue(1.0)
    widget.driveMaxSpin.setValue(2.0)
    widget.laserCombo.addItem('LED')
    controller = CalibrationRunController.__new__(CalibrationRunController)
    controller.__dict__.update(_widget=widget, _master=SimpleNamespace(lasersManager={
        'LED': SimpleNamespace(valueRangeMin=None, valueRangeMax=None, rawValueUnits='')}))
    controller._showLaserDrive()
    assert (widget.driveMinSpin.value(), widget.driveMaxSpin.value()) == (1.0, 2.0)


def test_calibrations_window_lists_and_describes_polarisation_files(qtbot, demo_calibration,
                                                                    tmp_path):
    from types import SimpleNamespace

    from imswitch.imcontrol._test.unit.test_device_lifecycle import _master
    from imswitch.imcontrol.controller.controllers.CalibrationsController import (
        CalibrationsController)
    from imswitch.imcontrol.model.calibrations import CalibrationStore
    from imswitch.imcontrol.view.widgets.CalibrationsWidget import CalibrationsWidget

    PolarisationCalibrationStore(tmp_path).add(demo_calibration)
    widget = CalibrationsWidget(None)
    qtbot.addWidget(widget)
    controller = CalibrationsController(
        None, SimpleNamespace(sharedAttrs={}), _master(), widget=widget, factory=None,
        moduleCommChannel=None, store=CalibrationStore(tmp_path),
        setupFilePath=lambda: tmp_path / 'setup.json')
    controller.refresh()
    assert [e['id'] for e in controller.model()['polarisation']] == [demo_calibration.id]
    group = next(widget.tree.topLevelItem(i) for i in range(widget.tree.topLevelItemCount())
                 if widget.tree.topLevelItem(i).text(0).startswith('Polarisation'))
    widget.tree.setCurrentItem(group.child(0))
    text = widget.detailsText.toPlainText()
    assert 'Polarisation calibration' in text and 'Model: retardance' in text
    assert not widget.activateButton.isEnabled()


# ------------------------------------------------------ positioner scale
def _scale_rig(true_um_per_v=10.0, configured=8.0):
    """A real NI-DAQ positioner manager (fake DAQ) configured with the wrong
    µm per volt, and a camera that sees the stage move by the true amount."""
    from types import SimpleNamespace

    from scipy import ndimage

    from imswitch.imcontrol._test.unit.test_laser_power_lut import FakeDaq
    from imswitch.imcontrol.model.managers.positioners.NidaqPositionerManager import (
        NidaqPositionerManager)

    daq = FakeDaq()
    from imswitch.imcontrol.model.SetupInfo import PositionerInfo
    info = PositionerInfo(managerName='NidaqPositionerManager', managerProperties={
        'conversionFactor': configured, 'minVolt': 0.0, 'maxVolt': 10.0},
        axes=['X'], forPositioning=True)
    manager = NidaqPositionerManager(info, 'stageX', nidaqManager=daq)
    manager.setPosition(40.0, 'X')                       # 5 V
    rng = np.random.default_rng(3)
    scene = ndimage.gaussian_filter(rng.random((200, 200)), 3)
    pixel = 0.1

    class Camera:
        pixelSizeUm = [1.0, pixel, pixel]
        frames = 0

        def getLatestFrameShared(self):
            Camera.frames += 1
            x_um = daq.voltage * true_um_per_v            # where the stage really is
            moved = ndimage.shift(scene, (0, -(x_um - 50.0) / pixel), order=3, mode='nearest')
            return moved + 1e-3 * rng.random(moved.shape)
    master = SimpleNamespace(positionersManager={'stageX': manager},
                             detectorsManager={'cam': Camera()})
    return master, manager, daq


def test_positioner_scale_corrects_a_wrong_conversion(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)
    import json

    master, manager, daq = _scale_rig(true_um_per_v=10.0, configured=8.0)
    setup = tmp_path / 'setup.json'
    setup.write_text(json.dumps({'positioners': {'stageX': {
        'managerProperties': {'conversionFactor': 8.0, 'minVolt': 0, 'maxVolt': 10}}}}))
    monkeypatch.setattr('imswitch.imcommon.model.dirtools.getCalibrationsDir',
                        lambda: str(tmp_path / 'cal'))
    controller = CalibrationRunController.__new__(CalibrationRunController)
    controller.__dict__.update(_master=master, _lastScale=None,
                               _CalibrationRunController__logger=SimpleNamespace(
                                   warning=lambda *a: None))
    monkeypatch.setattr(controller, '_setupFilePath', lambda: setup, raising=False)
    info = controller.measurePositionerScale('stageX', 'cam', step_um=2.0, settle_s=0.0,
                                             apply=True, save_to_setup=True)
    # the stage moved 10 µm/V but was told 8: the image moves 1.25 x the command
    assert info['factor'] == pytest.approx(1.25, rel=0.02)
    assert info['new_conversion'] == pytest.approx(10.0, rel=0.02)
    assert abs(info['direction_deg']) < 2.0 or abs(abs(info['direction_deg']) - 180) < 2.0
    assert manager.conversionFactor == pytest.approx(10.0, rel=0.02)
    assert daq.voltage == pytest.approx(5.0)               # the stage is back where it was
    assert json.loads(setup.read_text())['positioners']['stageX'][
        'managerProperties']['conversionFactor'] == pytest.approx(10.0, rel=0.02)
    assert info['applied'] and info['saved']


def test_an_applied_scale_reaches_the_scans_too(monkeypatch, tmp_path):
    """Scans take the conversion from the setup, the hand moves from the
    manager: applying a measured scale changes both, so they agree."""
    from types import SimpleNamespace

    from imswitch.imcontrol.model.managers.scan_engines.NidaqScanEngine import NidaqScanEngine

    master, manager, daq = _scale_rig(true_um_per_v=10.0, configured=8.0)
    setup = SimpleNamespace(positioners={'stageX': SimpleNamespace(
        managerProperties={'conversionFactor': 8.0, 'minVolt': 0.0, 'maxVolt': 10.0})})
    monkeypatch.setattr('imswitch.imcommon.model.dirtools.getCalibrationsDir',
                        lambda: str(tmp_path / 'cal'))
    controller = _scale_controller(master)
    controller.__dict__['_setupInfo'] = setup
    info = controller.measurePositionerScale('stageX', 'cam', step_um=2.0, settle_s=0.0,
                                             apply=True)
    assert info['applied'] and not info['saved']
    scans = NidaqScanEngine(None, nidaqManager=None, setupInfo=setup)
    assert scans._positionerProps('stageX')['conversionFactor'] == pytest.approx(
        manager.conversionFactor)
    assert manager.conversionFactor == pytest.approx(10.0, rel=0.02)


def test_an_applied_scale_makes_the_scan_panels_design_anew(monkeypatch, tmp_path):
    """A scan panel's cached design is in volts under parameters in µm: the
    same next scan reused the old factor's volts until something else changed."""
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.ScanControllerAdvanced import (
        ScanControllerAdvanced)

    master, manager, daq = _scale_rig(true_um_per_v=10.0, configured=8.0)
    setup = SimpleNamespace(positioners={'stageX': SimpleNamespace(
        managerProperties={'conversionFactor': 8.0, 'minVolt': 0.0, 'maxVolt': 10.0})})
    monkeypatch.setattr('imswitch.imcommon.model.dirtools.getCalibrationsDir',
                        lambda: str(tmp_path / 'cal'))
    scan = ScanControllerAdvanced.__new__(ScanControllerAdvanced)
    scan.__dict__['_designCache'] = ('params', 'volts from 8 µm/V', 'info')
    told = []
    other = SimpleNamespace(positionerScaleChanged=told.append)
    controller = _scale_controller(master)
    controller.__dict__['_setupInfo'] = setup
    controller.__dict__['_commChannel'] = SimpleNamespace(
        controllerRegistry=lambda: {'Scan': scan, 'Other': other, 'Plain': object()})
    controller.measurePositionerScale('stageX', 'cam', step_um=2.0, settle_s=0.0, apply=True)
    assert scan.__dict__['_designCache'] is None
    assert told == ['stageX']


def test_measuring_without_apply_changes_neither(monkeypatch, tmp_path):
    from types import SimpleNamespace

    master, manager, daq = _scale_rig(true_um_per_v=10.0, configured=8.0)
    setup = SimpleNamespace(positioners={'stageX': SimpleNamespace(
        managerProperties={'conversionFactor': 8.0, 'minVolt': 0.0, 'maxVolt': 10.0})})
    monkeypatch.setattr('imswitch.imcommon.model.dirtools.getCalibrationsDir',
                        lambda: str(tmp_path / 'cal'))
    controller = _scale_controller(master)
    controller.__dict__['_setupInfo'] = setup
    controller.measurePositionerScale('stageX', 'cam', step_um=2.0, settle_s=0.0)
    assert manager.conversionFactor == 8.0
    assert setup.positioners['stageX'].managerProperties['conversionFactor'] == 8.0


def _scale_controller(master):
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)

    controller = CalibrationRunController.__new__(CalibrationRunController)
    controller.__dict__.update(_master=master, _lastScale=None,
                               _CalibrationRunController__logger=SimpleNamespace(
                                   warning=lambda *a: None))
    return controller


def test_positioner_scale_uses_the_pixel_size_of_binned_frames(monkeypatch, tmp_path):
    # At 2x2 binning pixelSizeUm (the unbinned size) is half a frame pixel;
    # taking it as the frame pixel halved the corrected conversion factor.
    master, manager, daq = _scale_rig(true_um_per_v=10.0, configured=8.0)
    cam = master.detectorsManager['cam']
    cam.binning = 2
    cam.pixelSizeUm = [1.0, 0.05, 0.05]
    monkeypatch.setattr('imswitch.imcommon.model.dirtools.getCalibrationsDir',
                        lambda: str(tmp_path / 'cal'))
    info = _scale_controller(master).measurePositionerScale(
        'stageX', 'cam', step_um=2.0, settle_s=0.0)
    assert info['factor'] == pytest.approx(1.25, rel=0.02)
    assert info['new_conversion'] == pytest.approx(10.0, rel=0.02)


def test_positioner_scale_waits_for_a_running_scan_or_recording(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from imswitch.imcontrol.model.calibrations.positioner_scale import PositionerScaleError

    master, manager, daq = _scale_rig(true_um_per_v=10.0, configured=8.0)
    monkeypatch.setattr('imswitch.imcommon.model.dirtools.getCalibrationsDir',
                        lambda: str(tmp_path / 'cal'))
    master.recordingManager = SimpleNamespace(record=True)
    with pytest.raises(PositionerScaleError, match='running'):
        _scale_controller(master).measurePositionerScale('stageX', 'cam', step_um=2.0,
                                                          settle_s=0.0)
    assert daq.voltage == pytest.approx(5.0)                 # nothing moved

    master.recordingManager = SimpleNamespace(record=False)
    controller = _scale_controller(master)
    controller.__dict__['_commChannel'] = SimpleNamespace(isScanRunning=lambda: True)
    with pytest.raises(PositionerScaleError, match='running'):
        controller.measurePositionerScale('stageX', 'cam', step_um=2.0, settle_s=0.0)


def test_positioner_scale_refuses_a_scanned_detector_and_a_blank_image():
    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)
    from imswitch.imcontrol.model.calibrations.positioner_scale import (
        PositionerScaleError, measure_shift)
    from imswitch.imcontrol.model.managers.detectors.DetectorManager import DetectorManager

    class Scanned(DetectorManager):
        pixelSizeUm = property(lambda self: [1.0, 0.5, 0.5])
    Scanned.__abstractmethods__ = frozenset()
    assert CalibrationRunController._scanDriven(Scanned.__new__(Scanned))
    with pytest.raises(PositionerScaleError, match='uniform'):
        measure_shift(np.zeros((32, 32)), np.zeros((32, 32)))


def test_window_measures_and_applies_a_positioner_scale(qtbot, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)
    from imswitch.imcontrol.view.widgets.CalibrationRunWidget import CalibrationRunWidget

    master, manager, daq = _scale_rig(true_um_per_v=10.0, configured=8.0)
    monkeypatch.setattr('imswitch.imcommon.model.dirtools.getCalibrationsDir',
                        lambda: str(tmp_path))
    widget = CalibrationRunWidget(None)
    qtbot.addWidget(widget)
    controller = CalibrationRunController(
        None, SimpleNamespace(sharedAttrs={}), master, widget=widget, factory=None,
        moduleCommChannel=None, instrumentsController=SimpleNamespace(
            getPolarisationCalibrations=lambda: [], _instruments=lambda: {}))
    assert widget.scalePositionerCombo.currentText() == 'stageX'
    widget.scaleStepSpin.setValue(2.0)
    widget.scaleStartButton.click()
    qtbot.waitUntil(lambda: widget.scaleApplyButton.isEnabled(), timeout=60000)
    assert 'moves 1.2' in widget.scaleResultLabel.text(), widget.scaleResultLabel.text()
    widget.scaleApplyButton.click()
    assert manager.conversionFactor == pytest.approx(10.0, rel=0.02)


def test_states_become_named_positions_of_both_rotators(monkeypatch, tmp_path, demo_calibration):
    from types import SimpleNamespace

    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)
    from imswitch.imcontrol.model import configfiletools
    from imswitch.imcontrol.model.SetupInfo import RotatorInfo, SetupInfo

    monkeypatch.setattr('imswitch.imcontrol.model.calibrations.store.default_store_root',
                        lambda: tmp_path)
    PolarisationCalibrationStore(tmp_path).add(demo_calibration)
    cal = demo_calibration

    class Rot:
        def __init__(self):
            self._rotatorInfo = RotatorInfo(managerName='X')
            self.positionToleranceDeg = 0.1

        def getNamedPositions(self):
            return dict(self._rotatorInfo.namedPositions or {})

        def namedPositionInfo(self, positions):
            from dataclasses import replace
            from imswitch.imcontrol.model.SetupInfo import validateRotatorPositions
            validateRotatorPositions(dict(positions), 0.1)
            return replace(self._rotatorInfo, namedPositions=dict(positions))
    rotators = {c: Rot() for c in cal.controls}
    saved = []
    monkeypatch.setattr(configfiletools, 'loadOptions', lambda: (SimpleNamespace(), None))
    monkeypatch.setattr(configfiletools, 'saveSetupInfo',
                        lambda options, staged, sections: saved.append(sections))
    controller = CalibrationRunController.__new__(CalibrationRunController)
    controller.__dict__.update(
        _master=SimpleNamespace(rotatorsManager=rotators),
        _setupInfo=SetupInfo(rotators={c: RotatorInfo(managerName='X') for c in cal.controls}))
    # H, +45 and RCP share a plate angle: allowed, they are commands, not readback matches
    both = controller.savePolarisationStates(cal.id, {'H': (0.0, 0.0), '+45': (45.0, 0.0),
                                                      'RCP': (0.0, 45.0)}, save_to_setup=False)
    assert set(both['positions']) == {'pol-H', 'pol-+45', 'pol-RCP'} and not saved
    assert all(not p.matchByAngle for r in rotators.values()
               for p in r.getNamedPositions().values())
    out = controller.savePolarisationStates(cal.id, {'a': (10.0, 5.0), 'b': (50.0, 20.0),
                                                     'c': (-30.0, -15.0)})
    assert set(out['positions']) == {'pol-a', 'pol-b', 'pol-c'}
    assert saved and all(set(r.getNamedPositions()) >= set(out['positions'])
                         for r in rotators.values())

    assert rotators[cal.controls[0]].getNamedPositions()['pol-a'].label == 'a'



def test_states_become_setup_modes_of_a_rotator_group(monkeypatch, tmp_path, demo_calibration):
    """Through a real SetupModeController and the real Rotator controller's mode
    hooks: each state is a mode that follows its named position."""
    from dataclasses import replace
    from types import SimpleNamespace

    from imswitch.imcommon.model import dirtools
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController
    from imswitch.imcontrol.controller.controllers.CalibrationRunController import (
        CalibrationRunController)
    from imswitch.imcontrol.controller.controllers.RotatorController import RotatorController
    from imswitch.imcontrol.model import configfiletools
    from imswitch.imcontrol.model.SetupInfo import RotatorInfo, SetupInfo, validateRotatorPositions
    from imswitch.imcontrol.model.managers.rotators.RotatorManager import RotatorCapabilities

    monkeypatch.setattr(dirtools.UserFileDirs, 'Root', str(tmp_path / 'root'), raising=False)
    monkeypatch.setattr('imswitch.imcontrol.model.calibrations.store.default_store_root',
                        lambda: tmp_path)
    PolarisationCalibrationStore(tmp_path).add(demo_calibration)
    cal = demo_calibration
    monkeypatch.setattr(configfiletools, 'loadOptions', lambda: (SimpleNamespace(), None))
    monkeypatch.setattr(configfiletools, 'saveSetupInfo', lambda *a, **k: None)

    class Rot:
        capabilities = RotatorCapabilities(positionReadback=True)

        def __init__(self):
            self._rotatorInfo = RotatorInfo(managerName='X')

        def getNamedPositions(self):
            return dict(self._rotatorInfo.namedPositions or {})

        def namedPositionInfo(self, positions):
            validateRotatorPositions(dict(positions), 0.1)
            return replace(self._rotatorInfo, namedPositions=dict(positions))

        def _withinTolerance(self, a, b):
            return abs(a - b) <= 0.1
    class Pairs(dict):                      # iterates (name, manager) like MultiManager
        def __iter__(self):
            return iter(self.items())
    rotators = Pairs({c: Rot() for c in cal.controls})
    rotatorController = RotatorController.__new__(RotatorController)
    rotatorController.__dict__.update(_master=SimpleNamespace(rotatorsManager=rotators))
    modes = SetupModeController({'Rotator': rotatorController}, SetupInfo())
    controller = CalibrationRunController.__new__(CalibrationRunController)
    controller.__dict__.update(
        _master=SimpleNamespace(rotatorsManager=rotators), _setupModes=modes,
        _setupInfo=SetupInfo(rotators={c: RotatorInfo(managerName='X') for c in cal.controls}))
    out = controller.savePolarisationModes(cal.id, {'H': (0.0, 0.0), 'RCP': (0.0, 45.0)})
    assert out['modes'] == ['Polarisation H', 'Polarisation RCP']
    assert set(modes.listSetupModes()) == set(out['modes'])
    mode = modes._loadModeByName('Polarisation RCP')
    assert mode['groupId'] == out['group'] and mode['includedComponents'] == ['Rotator']
    rows = mode['state']['Rotator']['rotators']
    assert {r['position_source']['reference'] for r in rows.values()} == {'pol-RCP'}
    # asking again updates the same modes and keeps one group
    controller.savePolarisationModes(cal.id, {'H': (0.0, 0.0), 'RCP': (0.0, 45.0)})
    assert len([g for g in modes.listSetupModeGroups() if g['label'] == 'Polarisation']) == 1
    # the saved binding resolves to the named position's angle
    for rotator, row in rows.items():
        angle = RotatorController._resolvePositionSource(rotators[rotator], row['position_source'])
        assert angle == pytest.approx(
            rotators[rotator].getNamedPositions()['pol-RCP'].angleDeg)
