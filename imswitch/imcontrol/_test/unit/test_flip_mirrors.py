from imswitch.imcontrol.controller.controllers import FlipMirrorController
from imswitch.imcontrol.model.SetupInfo import FlipMirrorInfo
from imswitch.imcontrol.model.managers.FlipMirrorsManager import FlipMirrorsManager
from imswitch.imcontrol.view.widgets import FlipMirrorWidget


def _mock_info(**overrides):
    values = {
        "managerName": "ThorlabsMFF_mock",
        "serial": "MFF001",
        "initialState": 1,
        "stateNames": {"0": "Out", "1": "In"},
    }
    values.update(overrides)
    return FlipMirrorInfo(**values)


def test_flip_mirrors_manager_loads_mock():
    manager = FlipMirrorsManager({"Mirror": _mock_info()})

    assert manager.hasDevices()
    assert manager.getAllDeviceNames() == ["Mirror"]

    mirror = manager["Mirror"]
    assert mirror.is_connected()
    assert mirror.get_state() == 1
    assert mirror.get_state_names() == {0: "Out", 1: "In"}

    mirror.move_to(0)
    assert mirror.get_state() == 0

    manager.finalize()
    assert not mirror.is_connected()


def test_flip_mirrors_manager_loads_canonical_mock_name():
    manager = FlipMirrorsManager({
        "Mirror": _mock_info(managerName="ThorlabsMFFMockManager")
    })

    mirror = manager["Mirror"]
    assert mirror.__class__.__name__ == "MockThorlabsMFFManager"
    assert mirror.is_connected()

    manager.finalize()


def test_flip_mirrors_manager_loads_canonical_hardware_class():
    from imswitch.imcontrol.model.managers.flipMirrors.ThorlabsMFF import (
        ThorlabsMFF,
        ThorlabsMFFManager,
    )

    assert ThorlabsMFF is ThorlabsMFFManager


def test_flip_mirror_lazy_exports_are_registered():
    assert FlipMirrorController.__name__ == "FlipMirrorController"
    assert FlipMirrorWidget.__name__ == "FlipMirrorWidget"


def test_format_1_flip_mirror_names_reach_the_manager():
    """serial_number / initial_state / state_names, top level or in
    managerProperties, are upgraded by the info class; the manager reads only
    the format 2 fields."""
    from imswitch.imcontrol.model.setup_migration import upgradeDeviceEntry
    entry, _ = upgradeDeviceEntry({"managerName": "ThorlabsMFF_mock", "initial_state": 1,
                                   "state_names": {"0": "Out", "1": "In"}}, "flipMirrors")
    top = FlipMirrorInfo(**entry)
    entry, _ = upgradeDeviceEntry({"managerName": "ThorlabsMFF_mock", "managerProperties": {
        "initial_state": 1, "state_names": {"0": "Out", "1": "In"}}}, "flipMirrors")
    nested = FlipMirrorInfo(**entry)
    for info in (top, nested):
        assert (info.initialState, info.stateNames) == (1, {"0": "Out", "1": "In"})
        assert info.managerProperties == {}
        mirror = FlipMirrorsManager({"Mirror": info})["Mirror"]
        assert mirror.get_state() == 1
        assert mirror.get_state_names() == {0: "Out", 1: "In"}

    entry, _ = upgradeDeviceEntry({"managerName": "ThorlabsMFFManager", "managerProperties": {
        "serial_number": "MFF123", "invert": True}}, "flipMirrors")
    real = FlipMirrorInfo(**entry)
    assert (real.serial, real.invert) == ("MFF123", True)


def test_flip_mirror_managers_ignore_old_names_in_manager_properties():
    """No fallback: an object that was not upgraded is not read."""
    from types import SimpleNamespace
    from imswitch.imcontrol.model.managers.flipMirrors.ThorlabsMFF_mock import MockThorlabsMFFManager
    info = SimpleNamespace(initialState=None, stateNames=None,
                           managerProperties={"initial_state": 1, "state_names": {"0": "x"}})
    mirror = MockThorlabsMFFManager(info, "m")
    assert mirror.get_state() == 0 and mirror.get_state_names() == {0: "0", 1: "1"}
