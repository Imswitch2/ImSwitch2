from pathlib import Path

import pytest

from imswitch.imcontrol.model.SetupInfo import SetupInfo
from imswitch.imcontrol.model.managers import (
    DetectorsManager,
    LasersManager,
    NidaqManager,
    PositionersManager,
    RS232sManager,
    RotatorsManager,
)


pytestmark = pytest.mark.nohardware


PROFILE_PATH = (
    Path(__file__).resolve().parent
    / "_data"
    / "user_defaults"
    / "imcontrol_setups"
    / "example_no_hardware.json"
)


def _load_no_hardware_setup():
    return SetupInfo.from_json(PROFILE_PATH.read_text(), infer_missing=True)


def test_no_hardware_profile_parses():
    setup_info = _load_no_hardware_setup()

    assert setup_info.detectors["Mock Camera"].managerName == "AVManager"
    assert setup_info.detectors["Mock Camera"].simulate == "always"  # format 1 "cameraListIndex": "mock"
    assert setup_info.positioners["Mock X"].managerName == "MockPositionerManager"
    assert setup_info.positioners["Mock Y"].managerName == "MockPositionerManager"
    assert setup_info.nidaq.simulation is True
    assert setup_info._catchAll["availableWidgets"]


def test_no_hardware_profile_drives_no_physical_io():
    """The default setup scans (galvos, a point detector and a laser on the
    NI-DAQ) so that Run works on a first start. Every channel it names must
    therefore be on a NI-DAQ that is declared simulated: nothing is output
    even on a computer that has a real ``Dev1``."""
    setup_info = _load_no_hardware_setup()

    assert setup_info.nidaq.simulation is True
    named = {name for name, device_info in setup_info.getAllDevices().items()
             if device_info.getAnalogChannel() is not None
             or device_info.getDigitalLine() is not None}
    assert named == {'Galvo X', 'Galvo Y', 'Mock 488 laser'}

    assert setup_info.rs232devices == {}
    assert setup_info.scan.lineClockLine is None
    assert setup_info.scan.frameStartClockLine is None
    assert setup_info.scan.frameEndClockLine is None


def test_no_hardware_profile_builds_core_managers():
    setup_info = _load_no_hardware_setup()
    nidaq_manager = NidaqManager(setup_info)
    rs232s_manager = RS232sManager(setup_info.rs232devices)
    low_level_managers = {
        "nidaqManager": nidaq_manager,
        "rs232sManager": rs232s_manager,
    }
    detectors_manager = DetectorsManager(setup_info.detectors, updatePeriod=300, **low_level_managers)
    positioners_manager = PositionersManager(setup_info.positioners, **low_level_managers)
    lasers_manager = LasersManager(setup_info.lasers, **low_level_managers)
    rotators_manager = RotatorsManager(setup_info.rotators, **low_level_managers)

    try:
        assert detectors_manager.hasDevices()
        assert detectors_manager.getCurrentDetectorName() == "Mock Camera"
        assert "Mock ThorCam TSI" in detectors_manager.getAllDeviceNames()
        assert positioners_manager.hasDevices()
        assert positioners_manager["Mock X"].position["X"] == 0
        assert positioners_manager["Mock Y"].position["Y"] == 0
        assert positioners_manager["Mock Kinesis XY"].position == {"X": 0.0, "Y": 0.0}
        assert lasers_manager.getAllDeviceNames() == ['Mock 488 laser']
        assert positioners_manager['Galvo X'].position['X'] == 0
        assert rotators_manager.hasDevices()
        assert rotators_manager["Mock K10CR1"].position == 0
        assert rotators_manager["Mock HWP"].position == 0
        assert rotators_manager["Mock QWP"].position == 0
    finally:
        detectors_manager.finalize()
        positioners_manager.finalize()
        lasers_manager.finalize()
        rotators_manager.finalize()


def test_no_hardware_profile_has_transient_mock_instruments():
    from imswitch.imcontrol.model.devices import DeviceRuntimeMode
    from imswitch.imcontrol.model.managers.InstrumentsManager import InstrumentsManager

    setup_info = _load_no_hardware_setup()
    rotators = RotatorsManager(setup_info.rotators)          # the mock PAX's waveplates
    instruments = InstrumentsManager(setup_info.instruments, rotatorsManager=rotators)
    try:
        assert set(instruments.getAllDeviceNames()) == {"Mock power meter", "Mock PAX"}
        for _name, instrument in instruments:
            assert instrument.runtimeMode is DeviceRuntimeMode.ABSENT   # not touched at startup
            assert instrument.getDeviceLifecycle().connect().success
            assert instrument.connected
    finally:
        instruments.finalize()
        rotators.finalize()
