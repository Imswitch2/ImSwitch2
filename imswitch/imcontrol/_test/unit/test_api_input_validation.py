"""API calls refuse input that would be accepted silently and do harm later."""
from types import SimpleNamespace

import pytest

from imswitch.imcontrol.controller.controllers.PositionerController import (
    PositionerController, _isPositiveFinite)
from imswitch.imcontrol.controller.controllers.RecordingController import RecordingController
from imswitch.imcontrol.controller.controllers.TilingController import TilingController


@pytest.mark.parametrize('value,ok', [(1, True), (0.5, True), (0, False), (-1, False),
                                      (float('nan'), False), (float('inf'), False),
                                      ('x', False), (None, False)])
def test_positive_finite(value, ok):
    assert _isPositiveFinite(value) is ok


def test_step_size_refuses_a_bad_value():
    fake = SimpleNamespace()
    with pytest.raises(ValueError):
        PositionerController.setPositionerStepSize(fake, 'Stage', -3)


def test_speed_on_a_positioner_without_it_says_so():
    manager = SimpleNamespace()
    fake = SimpleNamespace(_master=SimpleNamespace(positionersManager={'Stage': manager}))
    with pytest.raises(RuntimeError, match='does not support'):
        PositionerController.setSpeed(fake, 'Stage', 5)


def test_blank_recording_folder_is_refused():
    with pytest.raises(ValueError):
        RecordingController.setRecFolder(SimpleNamespace(), '  ')


def test_unknown_detector_to_record_is_refused():
    fake = SimpleNamespace(_master=SimpleNamespace(
        detectorsManager=SimpleNamespace(getAllDeviceNames=lambda: ['Camera'])))
    with pytest.raises(ValueError, match='nope'):
        RecordingController.setDetectorToRecord(fake, 'nope')


def test_a_non_finite_target_is_refused():
    with pytest.raises(ValueError):
        TilingController.addTarget(SimpleNamespace(), float('nan'), 1.0)


@pytest.mark.parametrize('value', [0, -5, float('nan'), 'long'])
def test_exposure_must_be_positive(value):
    from imswitch.imcontrol.controller.controllers.SettingsController import SettingsController
    with pytest.raises(ValueError):
        SettingsController.setDetectorParameter(SimpleNamespace(), 'Camera', 'exposure', value)
