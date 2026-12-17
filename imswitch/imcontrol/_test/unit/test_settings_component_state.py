"""
Unit tests for SettingsController unified state persistence.

These tests drive the REAL SettingsController against the REAL SettingsWidget
(pyqtgraph parameter trees with live signal connections) on top of fake detector
managers that record every hardware call.

That matters: an earlier version of these tests used Mock() parameter objects,
so no Qt signal ever fired and no manager was ever touched. They asserted only
that the widget fields had been written, and passed while ROI restore reached no
detector at all. Assert on the DETECTOR (crop/setBinning/setParameter), and use
the widget only to check it ends up mirroring hardware.

Covered:
- getComponentState snapshots hardware, not un-applied widget edits
- applyComponentState crops/bins/parameterizes each detector directly
- restoring one detector does not disturb another's restored frame
- read-only (camera-reported) parameters are neither saved nor written back
- non-croppable detectors (APD/PMT) are handled without spurious warnings
- STARTUP_RESTORE and SETUP_MODE_APPLY behave identically; neither acquires
- describeComponentState / getComponentStateHazards payload handling
"""

import pytest
from unittest.mock import MagicMock

from qtpy import QtWidgets

from imswitch.imcommon.model import getWidgetStatePersistence
from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.controller.controllers.SettingsController import SettingsController
from imswitch.imcontrol.model.managers.detectors.DetectorManager import (
    CAMERA_PIXEL_SIZE_PARAM, DetectorListParameter, DetectorNumberParameter,
)
from imswitch.imcontrol.view.widgets.SettingsWidget import SettingsWidget
from imswitch.imcontrol.view.widgets.DetectorSettingsTree import DetectorSettingsTree


@pytest.fixture
def qapp():
    """Ensure QApplication exists."""
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


@pytest.fixture(autouse=True)
def isolatePersistenceRegistry():
    """Constructing a real SettingsController registers it in the global
    persistence singleton; leaving it there leaks into other test modules."""
    yield
    getWidgetStatePersistence().unregister('Settings')


class FakeDetector:
    """Minimal DetectorManager stand-in that records hardware calls."""

    def __init__(self, name, croppable=True, fullShape=(2048, 2048)):
        self.name = name
        self.model = f'Model-{name}'
        self.forAcquisition = True
        self.croppable = croppable
        self.supportedBinnings = [1, 2, 4]
        self.binning = 1
        self.fullShape = fullShape
        self.frameStart = (0, 0)
        self.shape = fullShape
        self.pixelSizeUm = [1.0, 0.1, 0.1]
        self.actions = {}
        self.parameters = {
            'Set exposure time': DetectorNumberParameter(
                group='Timings', value=0.01, valueUnits='s', editable=True),
            # Camera-reported reading, not a setting.
            'Real exposure time': DetectorNumberParameter(
                group='Timings', value=0.0105, valueUnits='s', editable=False),
            'Trigger source': DetectorListParameter(
                group='Acquisition mode', value='Internal trigger',
                options=['Internal trigger', 'External "start-trigger"',
                         'External "frame-trigger"'],
                editable=True),
            CAMERA_PIXEL_SIZE_PARAM: DetectorNumberParameter(
                group='Miscellaneous', value=0.15, valueUnits='µm', editable=True),
        }
        self.calls = []

    def crop(self, hpos, vpos, hsize, vsize):
        self.calls.append(('crop', hpos, vpos, hsize, vsize))
        self.frameStart = (hpos, vpos)
        self.shape = (hsize, vsize)

    def setBinning(self, binning):
        self.calls.append(('setBinning', binning))
        self.binning = binning

    def setParameter(self, name, value):
        self.calls.append(('setParameter', name, value))
        self.parameters[name].value = value
        # A real camera re-reports its derived timings when the exposure is set
        # (cf. HamamatsuManager._updatePropertiesFromCamera).
        if name == 'Set exposure time':
            self.parameters['Real exposure time'].value = round(value * 1.05, 6)
        return self.parameters

    def cropCalls(self):
        return [call for call in self.calls if call[0] == 'crop']

    def parameterCalls(self):
        return [call for call in self.calls if call[0] == 'setParameter']


class FakeDetectorsManager:
    def __init__(self, detectors):
        self._detectors = {detector.name: detector for detector in detectors}
        self._current = detectors[0].name

    def hasDevices(self):
        return True

    def __iter__(self):
        return iter(self._detectors.items())

    def __getitem__(self, name):
        return self._detectors[name]

    def getAllDeviceNames(self):
        return list(self._detectors)

    def getCurrentDetectorName(self):
        return self._current

    def setCurrentDetector(self, name):
        self._current = name

    def execOn(self, name, func):
        return func(self._detectors[name])

    def execOnCurrent(self, func):
        return func(self._detectors[self._current])

    def execOnAll(self, func, condition=None):
        return {name: func(detector) for name, detector in self._detectors.items()
                if condition is None or condition(detector)}


def makeController(detectors):
    master = MagicMock()
    master.detectorsManager = FakeDetectorsManager(detectors)

    setupInfo = MagicMock()
    setupInfo.rois = {}

    commChannel = MagicMock()
    commChannel.getCenterViewbox.return_value = (1024, 1024)

    widget = SettingsWidget(options=MagicMock())
    controller = SettingsController(
        setupInfo, commChannel, master,
        widget=widget, factory=MagicMock(), moduleCommChannel=MagicMock(),
    )
    return controller


@pytest.fixture
def cameras(qapp):
    """Two cameras; Camera1 is the current (displayed) detector."""
    camera1 = FakeDetector('Camera1')
    camera2 = FakeDetector('Camera2')
    controller = makeController([camera1, camera2])
    for camera in (camera1, camera2):
        camera.calls.clear()
    return controller, camera1, camera2


@pytest.fixture
def settings_controller(cameras):
    controller, _, _ = cameras
    return controller


def savedState(detectorName='Camera1', **overrides):
    detector_state = {
        'binning': 2,
        'frame_mode': 'Custom',
        'x0': 512, 'y0': 256, 'width': 400, 'height': 300,
        'parameters': {
            'Set exposure time': 0.02,
            'Trigger source': 'External "frame-trigger"',
        },
    }
    detector_state.update(overrides)
    return {'detectors': {detectorName: detector_state}}


def test_settings_uses_extracted_detector_settings_tree(cameras):
    """Settings keeps the same per-detector tree after the view extraction."""
    controller, _, _ = cameras

    tree = controller._widget.trees['Camera1']

    assert isinstance(tree, DetectorSettingsTree)
    assert tree.p.param('Model') is not None
    assert tree.p.param('Image frame').param('Binning') is not None
    assert tree.p.param('Timings').param('Set exposure time') is not None


# --- snapshot -------------------------------------------------------------

def test_get_component_state_reads_hardware(cameras):
    """The snapshot reflects the detector, not the widget."""
    controller, camera1, _ = cameras
    camera1.binning = 4
    camera1.frameStart = (64, 32)
    camera1.shape = (256, 128)
    camera1.parameters['Set exposure time'].value = 0.05

    state = controller.getComponentState()['detectors']['Camera1']

    assert state['binning'] == 4
    assert (state['x0'], state['y0'], state['width'], state['height']) == (64, 32, 256, 128)
    assert state['parameters']['Set exposure time'] == 0.05
    assert state['frame_mode'] == 'Full chip'


def test_get_component_state_ignores_unapplied_widget_edits(cameras):
    """ROI typed into the widget but never applied must not be persisted."""
    controller, camera1, _ = cameras
    params = controller.allParams['Camera1']
    params.x0.setValue(999)
    params.width.setValue(111)

    state = controller.getComponentState()['detectors']['Camera1']

    assert (state['x0'], state['width']) == (*camera1.frameStart[:1], camera1.shape[0])


def test_get_component_state_omits_read_only_parameters(cameras):
    """Camera-reported readings are not settings and are not persisted."""
    controller, _, _ = cameras

    parameters = controller.getComponentState()['detectors']['Camera1']['parameters']

    assert 'Real exposure time' not in parameters
    assert 'Set exposure time' in parameters


# --- restore reaches hardware --------------------------------------------

@pytest.mark.parametrize('applyMode', [
    ComponentStateApplyMode.STARTUP_RESTORE,
    ComponentStateApplyMode.SETUP_MODE_APPLY,
])
def test_apply_component_state_crops_the_detector(cameras, applyMode):
    """The regression that started this: the saved ROI must reach crop()."""
    controller, camera1, _ = cameras

    warnings = controller.applyComponentState(savedState(), applyMode=applyMode)

    assert warnings == []
    assert camera1.cropCalls() == [('crop', 512, 256, 400, 300)]
    assert camera1.frameStart == (512, 256)
    assert camera1.shape == (400, 300)


def test_apply_component_state_sets_binning_on_the_saved_detector(cameras):
    """Binning must land on the restored detector, not the displayed one."""
    controller, camera1, camera2 = cameras

    controller.applyComponentState(
        savedState('Camera2', binning=4),
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE,
    )

    assert camera2.binning == 4
    assert camera1.binning == 1
    assert ('setBinning', 4) in camera2.calls
    assert camera1.calls == []


def test_apply_component_state_applies_trigger_mode(cameras):
    """Trigger mode is a setting and must be pushed to the manager."""
    controller, camera1, _ = cameras

    controller.applyComponentState(
        savedState(), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert ('setParameter', 'Trigger source', 'External "frame-trigger"') in camera1.calls
    assert camera1.parameters['Trigger source'].value == 'External "frame-trigger"'


def test_failed_trigger_restore_warns_and_widget_keeps_hardware_value(cameras):
    """A refused trigger write must not leave the settings tree displaying the
    saved value as though the camera accepted it."""
    controller, camera1, _ = cameras
    originalSetParameter = camera1.setParameter

    def rejectingSetParameter(name, value):
        if name == 'Trigger source':
            camera1.calls.append(('setParameter', name, value))
            raise RuntimeError('camera rejected trigger write')
        return originalSetParameter(name, value)

    camera1.setParameter = rejectingSetParameter

    warnings = controller.applyComponentState(
        savedState(), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    shown = controller._widget.trees['Camera1'].p.param(
        'Acquisition mode').param('Trigger source').value()
    assert any('Trigger source' in warning and 'camera rejected' in warning
               for warning in warnings)
    assert camera1.parameters['Trigger source'].value == 'Internal trigger'
    assert shown == 'Internal trigger'


def test_apply_component_state_skips_read_only_parameters(cameras):
    """Legacy files still carry camera readings; they must be ignored, and the
    hardware value refreshed rather than overwritten with a stale number."""
    controller, camera1, _ = cameras
    state = savedState()
    state['detectors']['Camera1']['parameters']['Real exposure time'] = 9.99

    warnings = controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert warnings == []
    assert all(call[1] != 'Real exposure time' for call in camera1.parameterCalls())
    # Refreshed from the restored exposure (0.02 * 1.05), not the saved 9.99.
    assert camera1.parameters['Real exposure time'].value == pytest.approx(0.021)


def test_apply_component_state_does_not_disturb_other_detectors(cameras):
    """Restoring Camera2 must not rewrite Camera1's already-restored frame.

    Previously frameMode.setValue() fired updateFrame() on the *displayed*
    detector, which opened a fresh 64x64 ROI overlay and wrote its geometry over
    Camera1's fields via ROIchanged()/getCurrentParams().
    """
    controller, camera1, camera2 = cameras

    controller.applyComponentState(
        savedState('Camera1'), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    controller.applyComponentState(
        savedState('Camera2', x0=100, y0=100, width=200, height=200),
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert camera1.frameStart == (512, 256)
    assert camera1.shape == (400, 300)
    params = controller.allParams['Camera1']
    assert (params.x0.value(), params.y0.value(),
            params.width.value(), params.height.value()) == (512, 256, 400, 300)


def test_widget_mirrors_hardware_after_restore(cameras):
    """The widget is a view of the resulting hardware state."""
    controller, camera1, _ = cameras

    controller.applyComponentState(
        savedState(), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    params = controller.allParams['Camera1']
    assert params.binning.value() == camera1.binning
    assert (params.x0.value(), params.y0.value()) == camera1.frameStart
    assert (params.width.value(), params.height.value()) == camera1.shape
    assert params.frameMode.value() == 'Custom'


def test_restore_survives_hardware_clamping(cameras):
    """When the detector snaps the ROI, the widget shows what hardware took."""
    controller, camera1, _ = cameras

    def snappingCrop(hpos, vpos, hsize, vsize):
        camera1.calls.append(('crop', hpos, vpos, hsize, vsize))
        camera1.frameStart = (hpos, vpos)
        camera1.shape = (hsize - 4, vsize - 4)  # driver step granularity
    camera1.crop = snappingCrop

    controller.applyComponentState(
        savedState(), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    params = controller.allParams['Camera1']
    assert (params.width.value(), params.height.value()) == (396, 296)


def test_round_trip_restores_exactly(cameras):
    """snapshot -> drift -> restore must reproduce the original hardware state."""
    controller, camera1, _ = cameras
    camera1.setBinning(2)
    camera1.crop(512, 256, 400, 300)
    camera1.setParameter('Set exposure time', 0.02)
    snapshot = controller.getComponentState()

    camera1.setBinning(1)
    camera1.crop(0, 0, 2048, 2048)
    camera1.setParameter('Set exposure time', 0.5)

    warnings = controller.applyComponentState(
        snapshot, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert warnings == []
    assert camera1.binning == 2
    assert camera1.frameStart == (512, 256)
    assert camera1.shape == (400, 300)
    assert camera1.parameters['Set exposure time'].value == 0.02


def test_apply_modes_behave_identically(cameras):
    """STARTUP_RESTORE and SETUP_MODE_APPLY produce the same hardware calls."""
    controller, camera1, camera2 = cameras

    controller.applyComponentState(
        savedState('Camera1'), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    startupCalls = list(camera1.calls)

    controller.applyComponentState(
        savedState('Camera2'), applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    setupModeCalls = list(camera2.calls)

    assert startupCalls == setupModeCalls


def test_apply_component_state_never_acquires(cameras):
    """Neither mode may start acquisition or live view."""
    controller, camera1, _ = cameras

    for applyMode in ComponentStateApplyMode:
        controller.applyComponentState(savedState(), applyMode=applyMode)

    forbidden = {'startAcquisition', 'stopAcquisition', 'startLive', 'flushBuffers'}
    assert not any(call[0] in forbidden for call in camera1.calls)


# --- a detector that refuses the ROI --------------------------------------

def test_adjust_frame_emits_detector_parameters_changed(cameras):
    controller, camera1, _ = cameras
    controller._commChannel.sigDetectorParametersChanged.emit.reset_mock()

    controller.adjustFrame(detector=camera1)

    controller._commChannel.sigDetectorParametersChanged.emit.assert_called_once_with('Camera1')


def test_adjust_frame_reports_a_refused_roi_instead_of_raising(cameras):
    """crop() raises when the camera rejects the ROI outright. adjustFrame runs
    from __init__'s execOnAll, so letting that propagate would abort controller
    construction and stop ImSwitch from starting."""
    controller, camera1, _ = cameras

    def refusingCrop(hpos, vpos, hsize, vsize):
        raise RuntimeError('camera remained at full frame')
    camera1.crop = refusingCrop

    failures = controller.adjustFrame(detector=camera1)

    assert [name for name, _ in failures] == ['Camera1']
    assert 'full frame' in failures[0][1]


def test_widget_shows_hardware_geometry_after_a_refused_roi(cameras):
    """The frame fields must fall back to what the detector really has, not
    keep displaying an ROI that was never applied."""
    controller, camera1, _ = cameras
    camera1.frameStart = (0, 0)
    camera1.shape = (2048, 2048)

    def refusingCrop(hpos, vpos, hsize, vsize):
        raise RuntimeError('camera remained at full frame')
    camera1.crop = refusingCrop

    params = controller.allParams['Camera1']
    params.x0.setValue(512)
    params.width.setValue(400)
    controller.adjustFrame(detector=camera1)

    assert (params.x0.value(), params.width.value()) == (0, 2048)


def test_restore_warnings_distinguish_skipped_from_hardware_failures(cameras):
    """A saved detector this setup doesn't have is routine; a setting the
    hardware refused is not. Only the latter should reach the operator."""
    from imswitch.imcommon.model import isCriticalRestoreWarning
    controller, camera1, _ = cameras

    warnings = controller.applyComponentState(
        savedState('NonExistentCam'), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert warnings and not any(isCriticalRestoreWarning(w) for w in warnings)

    def refusingCrop(hpos, vpos, hsize, vsize):
        raise RuntimeError('camera remained at full frame')
    camera1.crop = refusingCrop

    warnings = controller.applyComponentState(
        savedState('Camera1'), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert any(isCriticalRestoreWarning(w) for w in warnings)


# --- edge cases -----------------------------------------------------------

def test_non_croppable_detector_is_not_cropped(qapp):
    """APD/PMT/TimeTagger derive their shape from the scan; no ROI to restore."""
    apd = FakeDetector('APD', croppable=False)
    controller = makeController([apd])
    apd.calls.clear()

    warnings = controller.applyComponentState(
        savedState('APD'), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert warnings == []
    assert apd.cropCalls() == []
    assert apd.binning == 2


def test_named_legacy_roi_on_non_croppable_detector_reports_warning(qapp):
    apd = FakeDetector('APD', croppable=False)
    controller = makeController([apd])
    apd.calls.clear()

    warnings = controller.applyComponentState(
        savedState('APD'), applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)

    assert any('does not support ROI cropping' in warning for warning in warnings)
    assert apd.cropCalls() == []
    assert apd.binning == 2


def test_apply_component_state_missing_detector_warning(settings_controller):
    """A detector absent from the current setup is reported, not fatal."""
    warnings = settings_controller.applyComponentState(
        savedState('NonExistentCam'),
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE,
    )

    assert any('NonExistentCam' in warning and 'not present' in warning
               for warning in warnings)


def test_apply_component_state_unknown_parameter_warns(cameras):
    """A parameter that no longer exists on the detector is reported."""
    controller, camera1, _ = cameras
    state = savedState()
    state['detectors']['Camera1']['parameters']['Gone'] = 1

    warnings = controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert any('Gone' in warning for warning in warnings)
    assert camera1.frameStart == (512, 256)  # rest of the restore still applied


def test_apply_component_state_partial_roi_is_skipped(cameras):
    """An incomplete ROI must not be half-applied."""
    controller, camera1, _ = cameras
    state = savedState()
    del state['detectors']['Camera1']['height']

    controller.applyComponentState(
        state, applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert camera1.cropCalls() == []


# --- payload-only surface -------------------------------------------------

def test_describe_component_state(settings_controller):
    """describeComponentState returns a human-readable summary."""
    state = {
        'detectors': {
            'Camera1': {
                'binning': 2, 'frame_mode': 'Custom',
                'x0': 100, 'y0': 100, 'width': 256, 'height': 256,
                'parameters': {'Trigger source': 'External'},
            }
        }
    }

    summary = settings_controller.describeComponentState(state)

    assert any('Camera1' in line for line in summary)
    assert any('mode: Custom' in line for line in summary)
    assert any('ROI:' in line and '100' in line and '256' in line for line in summary)
    assert any('binning: 2' in line for line in summary)
    assert any('Trigger source' in line and 'External' in line for line in summary)


def test_describe_component_state_empty(settings_controller):
    """describeComponentState handles empty state."""
    summary = settings_controller.describeComponentState({'detectors': {}})

    assert len(summary) == 1
    assert 'no detector state' in summary[0]


# --- setup-file-owned parameters -----------------------------------------

@pytest.fixture
def configuredCameras(qapp):
    """A camera whose pixel size the setup file declares (0.082 µm)."""
    camera = FakeDetector('Camera1')
    camera.parameters[CAMERA_PIXEL_SIZE_PARAM].value = 0.082
    camera.configOwnedParameters = frozenset({CAMERA_PIXEL_SIZE_PARAM})
    controller = makeController([camera])
    camera.calls.clear()
    return controller, camera


def test_config_owned_parameter_is_not_persisted(configuredCameras):
    """A configured pixel size is optical calibration, not a runtime setting."""
    controller, _ = configuredCameras

    parameters = controller.getComponentState()['detectors']['Camera1']['parameters']

    assert CAMERA_PIXEL_SIZE_PARAM not in parameters
    assert 'Set exposure time' in parameters


def test_unconfigured_pixel_size_is_still_persisted(cameras):
    """Without cameraPixelSizeUm the value is the user's, so it must survive."""
    controller, _, _ = cameras

    parameters = controller.getComponentState()['detectors']['Camera1']['parameters']

    assert parameters[CAMERA_PIXEL_SIZE_PARAM] == 0.15


def test_stale_snapshot_cannot_override_the_configured_pixel_size(configuredCameras):
    """The bug: every recording was calibrated with the previous session's
    pixel size, because snapshots written before the setup file was edited
    still carried it and restore wrote them straight back."""
    controller, camera = configuredCameras

    warnings = controller.applyComponentState(
        savedState(parameters={CAMERA_PIXEL_SIZE_PARAM: 0.15}),
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE,
    )

    assert warnings == []
    assert camera.parameters[CAMERA_PIXEL_SIZE_PARAM].value == 0.082
    assert (CAMERA_PIXEL_SIZE_PARAM
            not in [call[1] for call in camera.parameterCalls()])


def test_widget_keeps_showing_the_configured_pixel_size(configuredCameras):
    """The display and the detector must not be allowed to disagree."""
    controller, camera = configuredCameras

    controller.applyComponentState(
        savedState(parameters={CAMERA_PIXEL_SIZE_PARAM: 0.15}),
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE,
    )

    shown = controller._widget.trees['Camera1'].p.param('Miscellaneous').param(
        CAMERA_PIXEL_SIZE_PARAM).value()
    assert shown == pytest.approx(0.082)
    assert shown == pytest.approx(camera.parameters[CAMERA_PIXEL_SIZE_PARAM].value)


# --- the widget must show what the detector holds ------------------------

def displayedValue(param):
    """What the operator actually sees, as opposed to what the param holds.

    pyqtgraph keeps a parameter and its tree item's editor in sync only via
    ``sigValueChanged``. A readback that suppresses that signal (``setValue(v,
    blockSignal=True)``) updates the parameter and leaves the spinbox on screen
    showing the previous value -- so asserting on ``param.value()`` passes while
    the panel misreports the hardware. Assert on this instead.
    """
    item = list(param.items.keys())[0]
    widget = item.widget
    return widget.currentText() if hasattr(widget, 'currentText') else widget.value()


def test_restore_updates_what_the_operator_sees(cameras):
    """Regression: the restore reached hardware but never repainted the panel.

    The ROI stayed applied across a restart while the fields still showed the
    pre-restore geometry.
    """
    controller, camera1, _ = cameras

    controller.applyComponentState(
        savedState(), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    params = controller.allParams['Camera1']
    assert (displayedValue(params.x0), displayedValue(params.y0)) == camera1.frameStart
    assert (displayedValue(params.width), displayedValue(params.height)) == camera1.shape
    assert int(displayedValue(params.binning)) == camera1.binning
    assert displayedValue(params.frameMode) == 'Custom'


def test_restored_display_does_not_push_stale_values_at_hardware(cameras):
    """An edit after a restore must build on the restored value, not the old one.

    While the fields showed pre-restore values, the embedded spinbox held them
    too -- so the next edit sent that stale number to the detector.
    """
    controller, camera1, _ = cameras
    controller.applyComponentState(
        savedState(), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)
    camera1.calls.clear()

    exposure = controller._widget.trees['Camera1'].p.param('Timings').param(
        'Set exposure time')
    assert displayedValue(exposure) == pytest.approx(0.02)

    list(exposure.items.keys())[0].widget.setValue(0.05)

    assert ('setParameter', 'Set exposure time', 0.05) in camera1.parameterCalls()
    assert camera1.parameters['Set exposure time'].value == pytest.approx(0.05)


def test_restore_readback_does_not_write_back_to_hardware(cameras):
    """Refreshing the panel from the detector must stay a pure read.

    The params emit "user intent" whoever set them, so an unguarded readback
    re-enters the write handlers -- which resolve their target through the
    *displayed* detector, not the one being restored.
    """
    controller, camera1, camera2 = cameras

    controller.applyComponentState(
        savedState('Camera2'), applyMode=ComponentStateApplyMode.STARTUP_RESTORE)

    assert camera1.calls == []
    assert camera2.cropCalls() == [('crop', 512, 256, 400, 300)]
    assert [call for call in camera2.calls if call[0] == 'setBinning'] == [('setBinning', 2)]


def test_configured_pixel_size_stays_on_screen_too(configuredCameras):
    """The config-owned value must win in the panel, not just in the manager."""
    controller, camera = configuredCameras

    controller.applyComponentState(
        savedState(parameters={CAMERA_PIXEL_SIZE_PARAM: 0.15}),
        applyMode=ComponentStateApplyMode.STARTUP_RESTORE,
    )

    shown = displayedValue(controller._widget.trees['Camera1'].p.param(
        'Miscellaneous').param(CAMERA_PIXEL_SIZE_PARAM))
    assert shown == pytest.approx(0.082)
    assert shown == pytest.approx(camera.parameters[CAMERA_PIXEL_SIZE_PARAM].value)


def comboItems(param):
    """The entries the combo box of a list parameter really offers (what the operator can pick)."""
    widget = list(param.items.keys())[0].widget
    return [widget.itemText(index) for index in range(widget.count())]


def test_a_detector_that_gains_binnings_and_options_refreshes_the_combos_without_a_rebuild(cameras):
    """A recovered camera is built with a placeholder binning list and gains the real one (and the
    options of its list parameters) when it is adopted: the next refresh must show them, and the
    binning it is at, in the same tree."""
    controller, camera1, _ = cameras
    tree = controller._widget.trees['Camera1']
    binning = controller.allParams['Camera1'].binning
    trigger = tree.p.param('Acquisition mode').param('Trigger source')
    camera1.supportedBinnings = [1]                        # the placeholder an absent camera has
    camera1.parameters['Trigger source'].options = ['Internal trigger']
    controller.updateParamsFromDetector(detector=camera1, blockSignals=True)
    assert comboItems(binning) == ['1'] and comboItems(trigger) == ['Internal trigger']
    camera1.calls.clear()

    camera1.supportedBinnings = [1, 2, 4, 8]               # adopted
    camera1.parameters['Trigger source'].options = ['Internal trigger', 'External "start-trigger"']
    camera1.binning = 2                                    # and it is at 2x
    controller.updateParamsFromDetector(detector=camera1, blockSignals=True)

    assert comboItems(binning) == ['1', '2', '4', '8']
    assert displayedValue(binning) == '2' and int(binning.value()) == 2
    assert comboItems(trigger) == ['Internal trigger', 'External "start-trigger"']
    assert controller._widget.trees['Camera1'] is tree
    assert camera1.calls == []                             # a refresh is a pure read: nothing reached the detector


def test_a_detector_that_grows_its_binning_list_in_place_is_still_refreshed(cameras):
    """The tree is handed the detector's own list object; a detector that extends it in place (the
    Micro-Manager camera does) must not make the combo look up to date."""
    controller, camera1, _ = cameras
    binning = controller.allParams['Camera1'].binning
    camera1.supportedBinnings[:] = [1]
    controller.updateParamsFromDetector(detector=camera1, blockSignals=True)
    assert comboItems(binning) == ['1']
    camera1.supportedBinnings[:] = [1, 2, 4, 8]
    controller.updateParamsFromDetector(detector=camera1, blockSignals=True)
    assert comboItems(binning) == ['1', '2', '4', '8']


def test_a_refresh_that_drops_the_displayed_binning_does_not_write_the_fallback_to_the_detector(cameras):
    """pyqtgraph moves the value to the first option when the shown one disappears; that is not a
    user choice and must not be sent to the detector."""
    controller, camera1, _ = cameras
    camera1.binning = 4
    controller.updateParamsFromDetector(detector=camera1, blockSignals=True)
    camera1.calls.clear()

    camera1.supportedBinnings = [1, 2]
    camera1.binning = 2
    controller.updateParamsFromDetector(detector=camera1, blockSignals=True)

    assert displayedValue(controller.allParams['Camera1'].binning) == '2'
    assert camera1.calls == []


def test_get_component_state_hazards_returns_empty(settings_controller):
    """Detector settings are passive configuration; no hazards in either mode."""
    state = savedState()

    for applyMode in ComponentStateApplyMode:
        assert settings_controller.getComponentStateHazards(
            state, applyMode=applyMode, context=None) == []


def test_component_name_and_schema_version():
    """SettingsController declares the canonical component identity."""
    assert SettingsController.componentName == 'Settings'
    assert SettingsController.stateSchemaVersion == 1
    assert SettingsController.legacyStateNames == ()


def test_semantic_trigger_switch_targets_exact_camera_even_when_update_all_is_checked(cameras):
    controller, camera1, camera2 = cameras
    controller.getCurrentParams().allDetectorsFrame.setValue(True)
    camera1.calls.clear()
    camera2.calls.clear()

    snapshot = controller.getDetectorTriggerSetting('Camera1')
    controller.setDetectorTriggerMode('Camera1', 'external_frame')

    assert snapshot == ('Trigger source', 'Internal trigger')
    assert ('setParameter', 'Trigger source', 'External "frame-trigger"') in camera1.calls
    assert not [
        call for call in camera2.calls
        if call[:2] == ('setParameter', 'Trigger source')
    ]
    assert camera1.parameters['Trigger source'].value == 'External "frame-trigger"'
    assert camera2.parameters['Trigger source'].value == 'Internal trigger'

    controller.setDetectorParameterExact('Camera1', *snapshot)
    assert camera1.parameters['Trigger source'].value == 'Internal trigger'


def test_semantic_trigger_mapping_supports_thorcam_operation_mode():
    detector = MagicMock()
    detector.name = 'ThorCam'
    detector.parameters = {
        'Operation Mode': DetectorListParameter(
            group='Trigger', value='Software', options=['Software', 'Hardware'], editable=True
        )
    }

    assert SettingsController._detectorTriggerSpec(detector) == (
        'Operation Mode', 'Software', 'Hardware'
    )


if __name__ == '__main__':
    pytest.main([__file__, '-v'])


def test_setup_mode_items_include_current_detector_and_individual_trigger(cameras):
    controller, camera1, _ = cameras
    camera1.configOwnedParameters = frozenset({CAMERA_PIXEL_SIZE_PARAM})
    item_ids = {item.id for item in controller.getSetupModeStateItems()}

    assert 'current_detector' in item_ids
    assert 'detector/Camera1/roi' in item_ids
    assert 'detector/Camera1/binning' in item_ids
    assert 'detector/Camera1/parameter/Trigger source' in item_ids
    assert f'detector/Camera1/parameter/{CAMERA_PIXEL_SIZE_PARAM}' not in item_ids


def test_granular_detector_current_selection_does_not_restore_other_settings(cameras):
    controller, camera1, camera2 = cameras
    controller._master.detectorsManager.setCurrentDetector('Camera2')
    saved = controller.prepareSetupModeState(controller.getComponentState())
    controller._master.detectorsManager.setCurrentDetector('Camera1')
    camera1.calls.clear()
    camera2.calls.clear()

    warnings = controller.applySetupModeState(
        saved,
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['current_detector'],
    )

    assert warnings == []
    assert controller._master.detectorsManager.getCurrentDetectorName() == 'Camera2'
    assert camera1.calls == []
    assert camera2.calls == []


def test_granular_detector_parameter_apply_leaves_roi_and_other_camera_untouched(cameras):
    controller, camera1, camera2 = cameras
    saved = controller.prepareSetupModeState(controller.getComponentState())
    saved['detectors']['Camera1']['parameters']['Trigger source'] = 'External "frame-trigger"'
    camera1.calls.clear()
    camera2.calls.clear()

    warnings = controller.applySetupModeState(
        saved,
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['detector/Camera1/parameter/Trigger source'],
    )

    assert warnings == []
    assert ('setParameter', 'Trigger source', 'External "frame-trigger"') in camera1.calls
    assert camera1.cropCalls() == []
    assert camera2.calls == []

# --- Semantic Setup Mode ROI (Fixed / Follow) ------------------------------

def test_setup_roi_items_are_semantic_and_frame_mode_is_not_separate(cameras):
    controller, _, _ = cameras
    specs = {spec.id: spec for spec in controller.getSetupModeStateItems()}
    assert specs['detector/Camera1/roi'].editor['kind'] == 'roi'
    assert 'detector/Camera1/frame_mode' not in specs
    assert specs['detector/Camera1/roi'].section == 'Camera1'


def test_fixed_setup_roi_sets_custom_without_touching_other_camera(cameras):
    controller, camera1, camera2 = cameras
    roi = {'kind': 'fixed', 'coordinates': [8, 12, 320, 240]}
    state = {'detectors': {'Camera1': {'roi_source': roi}}}
    warnings = controller.applySetupModeState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['detector/Camera1/roi'],
    )
    assert warnings == []
    assert camera1.cropCalls() == [('crop', 8, 12, 320, 240)]
    assert camera2.cropCalls() == []
    assert controller.allParams['Camera1'].frameMode.value() == 'Custom'


def test_follow_setup_roi_reloads_named_preset_on_every_apply(cameras):
    from types import SimpleNamespace

    controller, camera1, camera2 = cameras
    controller._setupInfo.rois['Main'] = SimpleNamespace(x=8, y=12, w=320, h=240)
    controller.allParams['Camera1'].frameMode.setLimits(['Full chip', 'Main', 'Custom'])
    state = {'detectors': {'Camera1': {
        'roi_source': {'kind': 'follow', 'preset': 'Main'},
    }}}
    kwargs = {'applyMode': ComponentStateApplyMode.SETUP_MODE_APPLY,
              'selectedItems': ['detector/Camera1/roi']}
    assert controller.applySetupModeState(state, **kwargs) == []
    assert camera1.cropCalls()[-1] == ('crop', 8, 12, 320, 240)
    assert controller.allParams['Camera1'].frameMode.value() == 'Main'
    controller._setupInfo.rois['Main'] = SimpleNamespace(x=16, y=20, w=360, h=280)
    wanted, actual = controller.getSetupModeComparisonValues(
        state, controller.getComponentState(),
    )
    item = 'detector/Camera1/roi'
    assert wanted[item] != actual[item]
    assert controller.applySetupModeState(state, **kwargs) == []
    assert camera1.cropCalls()[-1] == ('crop', 16, 20, 360, 280)
    wanted, actual = controller.getSetupModeComparisonValues(
        state, controller.getComponentState(),
    )
    assert wanted[item] == actual[item]
    assert camera2.cropCalls() == []


def test_follow_full_chip_uses_sensor_dimensions(cameras):
    controller, camera1, _ = cameras
    state = {'detectors': {'Camera1': {
        'roi_source': {'kind': 'follow', 'preset': 'Full chip'},
    }}}
    warnings = controller.applySetupModeState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['detector/Camera1/roi'],
    )
    assert warnings == []
    assert camera1.cropCalls()[-1] == ('crop', 0, 0, *camera1.fullShape)
    assert controller.allParams['Camera1'].frameMode.value() == 'Full chip'


def test_missing_follow_preset_fails_without_mutating_camera(cameras):
    controller, camera1, camera2 = cameras
    state = {'detectors': {'Camera1': {
        'roi_source': {'kind': 'follow', 'preset': 'Removed'},
        'binning': 2,
    }}}
    warnings = controller.applySetupModeState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['detector/Camera1/roi'],
    )
    assert any('unavailable' in str(w) for w in warnings)
    assert camera1.cropCalls() == []
    assert camera1.binning == 1
    assert camera2.cropCalls() == []
    assert controller.allParams['Camera1'].frameMode.value() == 'Full chip'


def test_semantic_roi_merge_removes_legacy_frame_mode_and_coordinates(cameras):
    controller, _, _ = cameras
    old = {'detectors': {'Camera1': {
        'frame_mode': 'Main', 'x0': 10, 'y0': 20,
        'width': 100, 'height': 80, 'binning': 1,
    }}}
    candidate = {'detectors': {'Camera1': {
        'roi_source': {'kind': 'fixed', 'coordinates': [4, 4, 200, 200]},
    }}}
    merged = controller.mergeSetupModeState(
        old, candidate, selectedParts=['detector/Camera1/roi'],
    )['detectors']['Camera1']
    assert merged == {'roi_source': {'kind': 'fixed',
                                    'coordinates': [4, 4, 200, 200]},
                      'binning': 1}


def test_update_preserves_follow_binding_and_recaptures_fixed_roi(cameras):
    controller, camera1, _ = cameras
    camera1.frameStart = (16, 20)
    camera1.shape = (320, 240)
    source = controller.getComponentState()
    previousFollow = {'detectors': {'Camera1': {
        'roi_source': {'kind': 'follow', 'preset': 'Main'},
    }}}
    follow = controller.prepareSetupModeState(source, previousState=previousFollow)
    assert follow['detectors']['Camera1']['roi_source'] == {
        'kind': 'follow', 'reference': 'Main',
    }
    previousFixed = {'detectors': {'Camera1': {
        'roi_source': {'kind': 'fixed', 'coordinates': [0, 0, 80, 80]},
    }}}
    fixed = controller.prepareSetupModeState(source, previousState=previousFixed)
    assert fixed['detectors']['Camera1']['roi_source'] == {
        'kind': 'fixed', 'value': [16, 20, 320, 240],
    }
    assert 'frame_mode' not in fixed['detectors']['Camera1']


def test_semantic_roi_draft_edit_does_not_touch_hardware(cameras):
    controller, camera1, camera2 = cameras
    state = controller.patchSetupModeStateItemValues(
        {'detectors': {}}, {'detector/Camera1/roi': {
            'kind': 'fixed', 'coordinates': [0, 0, 200, 300],
        }},
    )
    assert state['detectors']['Camera1']['roi_source']['kind'] == 'fixed'
    assert camera1.cropCalls() == camera2.cropCalls() == []
    with pytest.raises(ValueError):
        controller.patchSetupModeStateItemValues(
            state, {'detector/Camera1/roi': {
                'kind': 'fixed', 'coordinates': [-1, 0, 200, 300],
            }},
        )


def test_hardware_adjusted_fixed_roi_is_not_reported_as_success(cameras):
    controller, camera1, _ = cameras
    originalCrop = camera1.crop

    def snapped_crop(x, y, width, height):
        originalCrop(x + 4, y, width, height)

    camera1.crop = snapped_crop
    state = {'detectors': {'Camera1': {'roi_source': {
        'kind': 'fixed', 'coordinates': [8, 12, 320, 240],
    }}}}
    warnings = controller.applySetupModeState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['detector/Camera1/roi'],
    )
    assert any('adjusted by hardware' in str(w) for w in warnings)
    assert controller.allParams['Camera1'].frameMode.value() == 'Custom'
    wanted, actual = controller.getSetupModeComparisonValues(
        state, controller.getComponentState(),
    )
    assert wanted['detector/Camera1/roi'] != actual['detector/Camera1/roi']


def test_roi_only_ignores_settings_update_all_detectors_checkbox(cameras):
    controller, camera1, camera2 = cameras
    with controller._writebackSuppressed():
        controller.allParams['Camera1'].allDetectorsFrame.setValue(True)
    camera1.calls.clear()
    camera2.calls.clear()
    state = {'detectors': {'Camera1': {'roi_source': {
        'kind': 'fixed', 'coordinates': [4, 4, 200, 200],
    }}}}
    warnings = controller.applySetupModeState(
        state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['detector/Camera1/roi'],
    )
    assert warnings == []
    assert camera1.cropCalls() == [('crop', 4, 4, 200, 200)]
    assert camera2.cropCalls() == []


def test_new_setup_snapshot_full_chip_defaults_to_fixed_sensor(cameras):
    controller, camera, _ = cameras
    saved = controller.prepareSetupModeState(controller.getComponentState())
    assert saved['detectors']['Camera1']['roi_source'] == {
        'kind': 'fixed', 'value': [0, 0, *camera.fullShape],
    }
    assert 'frame_mode' not in saved['detectors']['Camera1']
    assert 'x0' not in saved['detectors']['Camera1']


def test_explicit_roi_follow_captures_reference_and_applies_deleted_preset_fallback(cameras):
    from types import SimpleNamespace
    from imswitch.imcontrol.controller.setup_mode_bindings import compareBinding, ComparisonStatus
    controller, camera1, camera2 = cameras
    controller._setupInfo.rois['Main'] = SimpleNamespace(x=8, y=12, w=320, h=240)
    item = 'detector/Camera1/roi'
    raw = controller.getComponentState()
    state, warnings = controller.prepareScopedSetupModeState(raw, selectedItems=[item],
        captureOptions={'bindings': {item: {'kind': 'follow', 'reference': 'Main'}}})
    assert not warnings
    binding = state['detectors']['Camera1']['roi_source']
    assert binding == {'kind': 'follow', 'reference': 'Main', 'fallback': [8, 12, 320, 240]}
    assert camera1.cropCalls() == camera2.cropCalls() == []
    del controller._setupInfo.rois['Main']
    warnings = controller.applySetupModeState(state, selectedItems=[item],
        applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert any('fallback' in str(w) for w in warnings)
    assert camera1.cropCalls()[-1] == ('crop', 8, 12, 320, 240)
    assert camera2.cropCalls() == []
    assert controller.allParams['Camera1'].frameMode.value() == 'Custom'
    entry = controller.getSetupModeBindingItems(state)[item]
    assert compareBinding(entry.binding, [8, 12, 320, 240], entry.spec).status == ComparisonStatus.UNVERIFIED
    controller._setupInfo.rois['Main'] = SimpleNamespace(x=8, y=12, w=320, h=240)
    # Identical geometry matches even when the UI label is Custom.
    assert compareBinding(entry.binding, controller.getSetupModeObservedItemValues(
        controller.getComponentState())[item], entry.spec).status == ComparisonStatus.MATCH


@pytest.mark.parametrize('refusal', ['raise', 'ignore'])
def test_binding_crop_skipped_when_requested_binning_not_applied(cameras, refusal):
    from types import SimpleNamespace
    controller, camera1, camera2 = cameras
    controller._setupInfo.rois['Main'] = SimpleNamespace(x=8, y=12, w=320, h=240)
    def refuse(_value):
        if refusal == 'raise':
            raise RuntimeError('binning refused')
    camera1.setBinning = refuse
    state = {'detectors': {'Camera1': {'binning': 2, 'roi_source': {
        'kind': 'follow', 'reference': 'Main', 'fallback': [16, 24, 640, 480]}}}}
    warnings = controller.applySetupModeState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY,
        selectedItems=['detector/Camera1/binning', 'detector/Camera1/roi'])
    assert any('binning was not restored' in str(w) for w in warnings)
    assert camera1.cropCalls() == camera2.cropCalls() == []


def test_update_preview_shows_changed_followed_roi_even_when_capture_preserves_it(cameras):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from imswitch.imcontrol.controller.SetupModeController import SetupModeController

    controller, camera1, camera2 = cameras
    controller._setupInfo.rois['Main'] = SimpleNamespace(x=0, y=0, w=512, h=512)
    item = 'detector/Camera1/roi'
    scope = {'Settings': {'kind': 'items', 'items': [item]}}
    saved, _ = controller.prepareScopedSetupModeState(controller.getComponentState(),
        selectedItems=[item], captureOptions={'bindings': {
            item: {'kind': 'follow', 'reference': 'Main'}}})
    backend = SetupModeController.__new__(SetupModeController)
    backend._logger = Mock()
    backend._getModeAwareControllers = lambda: {'Settings': controller}
    camera1.frameStart, camera1.shape = (0, 0), (256, 256)
    raw = controller.getComponentState()
    candidate, _ = controller.prepareScopedSetupModeState(raw,
        selectedItems=[item], previousState=saved)
    assert candidate == saved
    diff = backend.diffModeComponentsStructured({'Settings': saved}, {'Settings': candidate},
        runtimeStateByComponent={'Settings': raw}, stateScopes=scope)['Settings']
    assert diff['changed']
    assert any('512, 512 (expected)' in line for line in diff['lines'])
    assert any('256, 256 (current)' in line for line in diff['lines'])
    fixed, _ = controller.prepareScopedSetupModeState(raw, selectedItems=[item],
        previousState=saved, captureOptions={'bindings': {item: {'kind': 'fixed'}}})
    assert fixed['detectors']['Camera1']['roi_source'] == {
        'kind': 'fixed', 'value': [0, 0, 256, 256]}
    camera1.shape = (512, 512)
    diff = backend.diffModeComponentsStructured({'Settings': saved}, {'Settings': candidate},
        runtimeStateByComponent={'Settings': controller.getComponentState()},
        stateScopes=scope)['Settings']
    assert not diff['changed']
    assert camera1.cropCalls() == camera2.cropCalls() == []


# --- interactive ROI on a rotated / flipped live image -------------------

def _drawRoi(controller, camera, managerProperties, position, size):
    """Draw the ROI rectangle on the displayed image of ``camera`` and return
    the (x0, y0, width, height) the frame fields then hold."""
    from imswitch.imcontrol.model.SetupInfo import DetectorInfo

    # Format 1 spellings: the upgrade lifts them to the detector's fields.
    controller._setupInfo.detectors = {
        camera.name: DetectorInfo(managerName='MockDetector', forAcquisition=True,
                                  managerProperties=dict(managerProperties)),
    }
    roi = controller._widget.getROIGraphicsItem()
    roi.position = position
    roi.size = size
    controller.ROIchanged()
    params = controller.allParams[camera.name]
    return (params.x0.value(), params.y0.value(),
            params.width.value(), params.height.value())


@pytest.fixture
def wideCamera(qapp):
    camera = FakeDetector('Camera1', fullShape=(2448, 2048))
    controller = makeController([camera])
    controller.allParams['Camera1'].frameMode.setValue('Custom')
    return controller, camera


@pytest.mark.parametrize('managerProperties, expected', [
    ({}, (100, 200, 300, 150)),
    # Mirrored display: the same rectangle is at the other side of the sensor.
    ({'displayFlipX': True}, (2448 - 100 - 300, 200, 300, 150)),
    ({'displayFlipY': True}, (100, 2048 - 200 - 150, 300, 150)),
    ({'displayRotation': 180}, (2448 - 100 - 300, 2048 - 200 - 150, 300, 150)),
    # Quarter turn: displayed columns are sensor rows, and the sizes swap.
    ({'displayRotation': 90}, (2448 - 200 - 150, 100, 150, 300)),
    ({'displayTransform': {'rotation': 270}}, (200, 2048 - 100 - 300, 150, 300)),
])
def test_roi_drawn_on_transformed_display_selects_the_same_sensor_pixels(
        wideCamera, managerProperties, expected):
    """The ROI is drawn on the displayed (rotated/flipped) image; the frame
    fields are sensor coordinates. Taking the rectangle verbatim cropped a
    region mirrored about the sensor centre."""
    import numpy as np
    from imswitch.imcontrol.controller.display_transform import (
        apply_display_transform, display_transform_of,
    )
    from imswitch.imcontrol.model.SetupInfo import DetectorInfo

    controller, camera = wideCamera
    x0, y0, width, height = _drawRoi(
        controller, camera, managerProperties, (100, 200), (300, 150))
    assert (x0, y0, width, height) == expected

    # And by pixels: the crop, displayed, is what was inside the rectangle.
    transform = display_transform_of(DetectorInfo(
        managerName='MockDetector', forAcquisition=True, managerProperties=dict(managerProperties)))
    sensor = np.arange(2048 * 2448).reshape(2048, 2448)
    displayed = apply_display_transform(sensor, None, transform)[0]
    crop = sensor[y0:y0 + height, x0:x0 + width]
    assert np.array_equal(
        apply_display_transform(crop, None, transform)[0],
        displayed[200:350, 100:400],
    )


def test_roi_drawn_on_flipped_display_of_an_already_cropped_frame(wideCamera):
    """A second ROI is mirrored within the CURRENT crop, then offset by it."""
    controller, camera = wideCamera
    camera.frameStart = (400, 600)
    camera.shape = (1000, 800)

    geometry = _drawRoi(
        controller, camera, {'displayFlipX': True}, (100, 200), (300, 150))

    assert geometry == (400 + 1000 - 100 - 300, 600 + 200, 300, 150)
