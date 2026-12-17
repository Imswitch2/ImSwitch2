"""A light or flip mirror that is refused is switched off / closed first (second review, N2), on the real demo core.

The demo ``DShutter`` ("White Light Shutter") starts in a state that differs from load to load (measured on
MMCore 12.5.1: open about half of the time), and a refused device is never adopted, so nothing would ever close
it later. The fixture therefore opens it explicitly.
"""
from pathlib import Path

import pytest

from imswitch.imcontrol.model.SetupInfo import FlipMirrorInfo, LaserInfo, RS232Info
from imswitch_device_micromanager.core import MicroManagerCoreManager
from imswitch_device_micromanager.flipmirror import MicroManagerFlipMirrorManager
from imswitch_device_micromanager.light import MicroManagerLightManager
from mm_helpers import DEMO_CONFIG

WHITE = "White Light Shutter"
VOLTAGE = {"label": "DA", "property": "Voltage", "units": "V", "decimals": 2}


def cfg_without_startup(adapter_dir, tmp_path, extra=()):
    text = Path(adapter_dir, DEMO_CONFIG).read_text(encoding="utf-8").splitlines()
    kept = [line for line in text if not line.startswith("ConfigGroup,System,Startup,")]
    if extra:
        at = kept.index("Parent,Camera,DHub")
        kept = kept[:at] + ["Device,Laser,NotificationTester,NTSyncProperty"] + kept[at:]
    path = tmp_path / "off.cfg"
    path.write_text("\n".join(kept + list(extra)) + "\n", encoding="utf-8")
    return str(path)


@pytest.fixture
def hub(adapter_dir, tmp_path):
    h = MicroManagerCoreManager(RS232Info(managerName="micromanager.core", managerProperties={
        "adapterPaths": [adapter_dir], "configFile": cfg_without_startup(adapter_dir, tmp_path)}), "MMCore")
    h.host.core.setShutterOpen(WHITE, True)                 # what a .cfg or the adapter may leave behind
    yield h
    h.finalize()


def light(hub, label=WHITE, enable=None, power=None, hi=10, **extra):
    props = {"rs232device": "MMCore", "label": label, "enable": enable or {"kind": "shutter"}, **extra}
    if power is not None:
        props["power"] = power
    info = LaserInfo(managerName="micromanager.light", wavelength=0, valueRangeMin=0, valueRangeMax=hi,
                     managerProperties=props)
    return MicroManagerLightManager(info, "L", rs232sManager={"MMCore": hub})


def mirror(hub, label=WHITE, initial_state=None):
    info = FlipMirrorInfo(managerName="micromanager.flip-mirror", invert=False, initial_state=initial_state,
                          state_names={}, managerProperties={"rs232device": "MMCore", "label": label})
    return MicroManagerFlipMirrorManager(info, "M", rs232sManager={"MMCore": hub})


def test_a_shutter_light_refused_at_the_power_check_is_closed_first(hub):
    """cex_refused_open_shutter: the power device 'DA' is not loaded, so _check_power refuses."""
    with pytest.raises(ValueError, match=r"no device 'DA'.*switched off and read back off before this refusal"):
        light(hub, power=VOLTAGE)
    assert hub.host.core.getShutterOpen(WHITE) is False


def test_a_shutter_light_refused_at_the_power_limits_is_closed_first(hub):
    hub.host.load_device("DA", "DemoCamera", "D-DA")
    with pytest.raises(ValueError, match=r"accepts \[0, 10\].*off and read back off"):
        light(hub, power=VOLTAGE, hi=20)
    assert hub.host.core.getShutterOpen(WHITE) is False


def test_a_light_of_the_wrong_kind_on_an_open_shutter_closes_it_and_says_so(hub):
    """The label names a loaded Shutter but the setup says 'state': refused before any enable device is known."""
    with pytest.raises(ValueError, match=r"is a Shutter, not a State device.*was closed and read back closed"):
        light(hub, enable={"kind": "state", "on": 1, "off": 0})
    assert hub.host.core.getShutterOpen(WHITE) is False


def test_a_property_light_on_an_open_shutter_refused_before_it_resolves_closes_it(hub):
    with pytest.raises(ValueError, match=r"no property 'Nope'.*was closed and read back closed"):
        light(hub, enable={"kind": "property", "name": "Nope", "on": 1, "off": 0})
    assert hub.host.core.getShutterOpen(WHITE) is False


def test_a_state_light_refused_before_it_resolves_says_the_state_device_was_not_moved(hub):
    core = hub.host.core
    before = core.getState("LED")
    with pytest.raises(ValueError, match=r"NOT switched off: .*no state labelled 'Nope'.*State device.*did not move it"):
        light(hub, label="LED", enable={"kind": "state", "on": "470nm", "off": "Nope"})
    assert core.getState("LED") == before


def test_a_laser_left_on_by_the_cfg_is_switched_off_when_the_power_check_refuses(adapter_dir, tmp_path):
    """cex_refused_light_left_on: a Generic laser the .cfg switched on, refused at the power property."""
    cfg = cfg_without_startup(adapter_dir, tmp_path, ["ConfigGroup,System,Startup,Laser,TestProperty,1"])
    h = MicroManagerCoreManager(RS232Info(managerName="micromanager.core", managerProperties={
        "adapterPaths": [adapter_dir], "configFile": cfg, "allowStartupMotion": True}), "MMCore")
    try:
        core = h.host.core
        assert float(core.getProperty("Laser", "TestProperty")) == 1.0
        with pytest.raises(ValueError, match=r"no property 'NoSuchPower'.*switched off and read back off"):
            light(h, label="Laser", enable={"kind": "property", "name": "TestProperty", "on": 1, "off": 0},
                  power={"property": "NoSuchPower", "units": "mW", "decimals": 1})
        assert float(core.getProperty("Laser", "TestProperty")) == 0.0
    finally:
        h.finalize()


def test_a_refusal_that_cannot_close_the_shutter_says_so(hub, monkeypatch):
    class StuckOpen:
        """The real core, except that every shutter reads open."""

        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            return getattr(self._real, name)

        def getShutterOpen(self, label):
            return True

    monkeypatch.setattr(hub.host, "_core", StuckOpen(hub.host.core))
    with pytest.raises(ValueError, match=r"WARNING: the shutter 'White Light Shutter' could NOT be verified closed"):
        light(hub, enable={"kind": "state", "on": 1, "off": 0})


def test_a_flip_mirror_on_an_open_shutter_refused_for_an_opening_initial_state_closes_it_first(hub):
    with pytest.raises(ValueError, match=r"would open the Shutter.*was closed and read back closed"):
        mirror(hub, initial_state=1)
    assert hub.host.core.getShutterOpen(WHITE) is False


def test_a_flip_mirror_is_ready_only_after_the_shutter_is_verified_closed(hub, monkeypatch):
    seen = []
    real = MicroManagerFlipMirrorManager._close_shutter

    def watched(self, adopted):
        seen.append(self._ready)
        return real(self, adopted)

    monkeypatch.setattr(MicroManagerFlipMirrorManager, "_close_shutter", watched)
    m = mirror(hub)
    assert seen == [False] and m.is_connected() and hub.host.core.getShutterOpen(WHITE) is False
    m.finalize()


# ----------------------------------------------------- SF-b: the power property must not be the switch itself
@pytest.mark.parametrize("label, enable, prop", [
    (WHITE, {"kind": "shutter"}, "State"),
    ("LED", {"kind": "state", "on": "470nm", "off": "Closed"}, "State"),
])
def test_a_shutter_or_state_light_whose_power_is_the_devices_own_state_is_refused_and_off(hub, label, enable, prop):
    """cex_gate_alias: setValue(1) used to open the shutter while the manager said emission was off."""
    core = hub.host.core
    with pytest.raises(ValueError, match=rf"power.property '{prop}' is the property MMCore maps"):
        light(hub, label=label, enable=enable, power={"label": label, "property": prop, "units": "a.u.", "decimals": 0},
              hi=1)
    if label == WHITE:
        assert core.getShutterOpen(WHITE) is False
    if label == "LED":
        assert core.getState("LED") == int(core.getStateFromLabel("LED", "Closed"))


# ------------------------------------- third review, SF1: `off` is resolved and driven before anything else is refused
def _property_enable(on, off):
    return {"kind": "property", "name": "Voltage", "on": on, "off": off}


def test_a_property_light_refused_for_an_invalid_on_is_switched_off_first(hub):
    """cex_property_on_invalid: the device was left emitting; enable.on is out of limits, enable.off is valid."""
    hub.host.load_device("DA", "DemoCamera", "D-DA")
    core = hub.host.core
    core.setProperty("DA", "Voltage", 5)
    with pytest.raises(ValueError, match=r"99 \(enable.on\) is outside the limits.*switched off and read back off"):
        light(hub, label="DA", enable=_property_enable(99, 0), hi=1)
    assert float(core.getProperty("DA", "Voltage")) == 0.0


def test_a_state_light_refused_for_an_unknown_on_label_is_moved_to_off_first(hub):
    core = hub.host.core
    core.setState("LED", 1)
    with pytest.raises(ValueError, match=r"no state labelled 'Nope'.*switched off and read back off"):
        light(hub, label="LED", enable={"kind": "state", "on": "Nope", "off": "Closed"})
    assert core.getState("LED") == int(core.getStateFromLabel("LED", "Closed"))


def test_a_light_whose_off_cannot_be_resolved_says_it_was_not_switched_off_and_the_hub_is_in_error(hub):
    from imswitch.imcontrol.model.devices.status import DeviceConnectionState

    hub.host.load_device("DA", "DemoCamera", "D-DA")
    core = hub.host.core
    core.setProperty("DA", "Voltage", 5)
    with pytest.raises(ValueError, match=r"NOT switched off: .*99 \(enable.off\) is outside the limits.*check this light by hand"):
        light(hub, label="DA", enable=_property_enable(1, 99), hi=1)
    assert float(core.getProperty("DA", "Voltage")) == 5.0                   # nothing could be driven
    assert hub.connectionState is DeviceConnectionState.ERROR


# ------------------------------------- third review, SF2: a power write that changes the gate is detected, not listed
def _property_shutter_hub(adapter_dir, tmp_path):
    cfg = tmp_path / "ps.cfg"
    cfg.write_text("Device,Laser,NotificationTester,NTSyncProperty\nDevice,PS,Utilities,Property Shutter\n"
                   "Property,Core,Initialize,1\nProperty,PS,Target Device,Laser\nProperty,PS,Target Property,TestProperty\n",
                   encoding="utf-8")
    return MicroManagerCoreManager(RS232Info(managerName="micromanager.core", managerProperties={
        "adapterPaths": [adapter_dir], "configFile": str(cfg), "allowStartupMotion": True}), "MMCore")


def test_a_power_property_that_flips_the_gate_switches_the_light_off_and_errors_cex_invert_logic(adapter_dir, tmp_path):
    """The Utilities Property Shutter's 'Invert Logic' is a writable 0/1 property that no name list knew about."""
    from imswitch.imcontrol.model.devices.status import DeviceConnectionState

    h = _property_shutter_hub(adapter_dir, tmp_path)
    try:
        m = light(h, label="PS", power={"label": "PS", "property": "Invert Logic", "units": "a.u.", "decimals": 0}, hi=1)
        assert m._ready
        assert m.setValue(1) is False
        assert "power and gate are coupled" in m.lastError and "switched off and read back off" in m.lastError
        assert m.connectionState is DeviceConnectionState.ERROR and not m._ready
        assert h.host.core.getShutterOpen("PS") is False
        m.finalize()
    finally:
        h.finalize()


def test_a_coupled_power_write_is_a_checked_command_error_too(adapter_dir, tmp_path):
    from imswitch.imcontrol.model.managers.lasers.LaserManager import RawDriveError

    h = _property_shutter_hub(adapter_dir, tmp_path)
    try:
        m = light(h, label="PS", power={"label": "PS", "property": "Invert Logic", "units": "a.u.", "decimals": 0}, hi=1)
        with pytest.raises(RawDriveError, match="power and gate are coupled"):
            m.applyRawDrive(1)
        m.finalize()
    finally:
        h.finalize()


def test_the_rule_also_catches_a_gate_alias_the_early_refusal_does_not_know(hub, monkeypatch):
    """cex_gate_alias with the early name refusal switched off: power 'State' of a Shutter opens it."""
    import imswitch_device_micromanager.light as light_module

    monkeypatch.setattr(light_module, "SWITCH_PROPERTIES", ())
    core = hub.host.core
    m = light(hub, power={"label": WHITE, "property": "State", "units": "a.u.", "decimals": 0}, hi=1)
    assert m.setValue(1) is False
    assert "power and gate are coupled" in m.lastError
    assert core.getShutterOpen(WHITE) is False
    m.finalize()


def test_a_power_write_that_leaves_the_gate_alone_is_not_an_error(hub):
    hub.host.load_device("DA", "DemoCamera", "D-DA")
    m = light(hub, power=VOLTAGE)
    assert m.setValue(2.5) is True and m.lastError is None and m._ready
    m.finalize()


# ------------------------------------- third review, nits
def test_a_state_device_shutter_with_no_state_device_ends_in_error_and_is_not_ready(hub):
    """The demo 'LED Shutter' (a Shutter in front of a State device) has no 'State Device' once the Startup
    preset is stripped: it cannot be driven, and the light must not be reported ready (reviewer: 20 of 20)."""
    from imswitch.imcontrol.model.devices.status import DeviceConnectionState

    assert hub.host.core.getProperty("LED Shutter", "State Device") in ("", "None")
    m = light(hub, label="LED Shutter")
    assert m.connectionState is DeviceConnectionState.ERROR and not m._ready and not m.isUsable
    assert "did not read back off" in m.connectionStatusDetails
    m.finalize()


def test_the_enable_write_is_waited_for_before_it_is_read_back(hub, monkeypatch):
    calls = []
    real = hub.host.core

    class Spy:
        def __getattr__(self, name):
            return getattr(real, name)

        def waitForDevice(self, label):
            calls.append(("wait", label))
            return real.waitForDevice(label)

        def getShutterOpen(self, label):
            calls.append(("read", label))
            return real.getShutterOpen(label)

    monkeypatch.setattr(hub.host, "_core", Spy())
    m = light(hub)
    assert calls.index(("wait", WHITE)) < calls.index(("read", WHITE), calls.index(("wait", WHITE)))
    m.finalize()
