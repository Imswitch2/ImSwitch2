"""ROI and binning stay as they are while a recording holds the detector.

A recording file holds one frame shape per detector; a new ROI or binning
under a running recording used to make the writer fail and delete the file.
The Settings panel locks those controls for the recorded detectors, and every
path that would change them (Apply, the binning field, the API, a restore)
refuses with the reason.
"""
import pytest

from imswitch.imcontrol.controller.basecontrollers import ComponentStateApplyMode
from imswitch.imcontrol.model.managers import LeasePurpose

from .test_settings_component_state import (  # noqa: F401 - fixture
    FakeDetector, makeController, qapp, savedState,
)


@pytest.fixture
def recorded(qapp):  # noqa: F811
    """Camera1 is being recorded; Camera2 is not."""
    camera1, camera2 = FakeDetector('Camera1'), FakeDetector('Camera2')
    controller = makeController([camera1, camera2])
    leases = set()

    def leasedDetectorNames(purposes=None):
        assert set(purposes) == {LeasePurpose.RECORDING}
        return set(leases)

    controller._master.detectorsManager.leasedDetectorNames = leasedDetectorNames
    leases.add('Camera1')
    for camera in (camera1, camera2):
        camera.calls.clear()
    yield controller, camera1, camera2, leases
    timer = controller.__dict__.get('_recordingLockTimer')
    if timer is not None:
        timer.stop()


def test_apply_roi_is_refused_for_the_recorded_detector(recorded):
    controller, camera1, _, _ = recorded

    failures = controller.adjustFrame(detector=camera1)

    assert camera1.cropCalls() == []
    assert failures and 'being recorded' in failures[0][1]


def test_the_binning_field_does_not_reach_the_recorded_detector(recorded):
    controller, camera1, _, _ = recorded

    controller.allParams['Camera1'].binning.setValue(4)

    assert ('setBinning', 4) not in camera1.calls
    assert controller.allParams['Camera1'].binning.value() == camera1.binning == 1


def test_the_api_refuses_roi_and_binning_while_recording(recorded):
    controller, camera1, camera2, _ = recorded

    with pytest.raises(RuntimeError, match='being recorded'):
        controller.setDetectorBinning('Camera1', 2)
    with pytest.raises(RuntimeError, match='being recorded'):
        controller.setDetectorROI('Camera1', (0, 0), (128, 128))
    assert camera1.calls == []

    controller.setDetectorBinning('Camera2', 2)      # not recorded: allowed
    assert ('setBinning', 2) in camera2.calls


def test_a_restore_leaves_the_recorded_detectors_frame_alone(recorded):
    controller, camera1, _, _ = recorded

    warnings = controller.applyComponentState(
        savedState(), applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)

    assert camera1.cropCalls() == []
    assert ('setBinning', 2) not in camera1.calls
    assert any('being recorded' in str(warning) for warning in warnings)
    # The rest of the detector's settings are restored as before.
    assert ('setParameter', 'Set exposure time', 0.02) in camera1.calls


def test_the_frame_controls_are_locked_only_while_the_recording_holds_them(recorded):
    controller, _, _, leases = recorded
    camera1Params = controller.allParams['Camera1']
    camera2Params = controller.allParams['Camera2']

    controller._refreshRecordingLock()
    assert not camera1Params.binning.opts['enabled']
    assert not camera1Params.applyROI.opts['enabled']
    assert not camera1Params.frameMode.opts['enabled']
    assert camera2Params.binning.opts['enabled']

    leases.clear()                                  # the recording let go
    controller._refreshRecordingLock()
    assert camera1Params.binning.opts['enabled']
    assert camera1Params.applyROI.opts['enabled']



def test_exposure_only_setup_mode_is_not_a_frame_refusal(recorded):
    from imswitch.imcontrol.controller.setup_mode_apply_refusal import ComponentStateRefusal
    controller, camera1, _, _ = recorded
    state = {'detectors': {'Camera1': {'parameters': {'Set exposure time': 0.02}}}}
    warnings = controller.applyComponentState(state, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
    assert not any(isinstance(w, ComponentStateRefusal) for w in warnings)
    assert not any('being recorded' in str(w) for w in warnings)
    assert ('setParameter', 'Set exposure time', 0.02) in camera1.calls
