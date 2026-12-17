"""The safety rules of the bridge, on the real MMCore with Micro-Manager's demo adapters.

Nothing here touches hardware: MMCore loads the demo adapters' simulated devices.

1. A ``.cfg`` whose Startup preset (or post-init property) acts on a stage, shutter, filter wheel or
   output is refused before MMCore loads it, at start and at reconnect, unless the hub says
   ``allowStartupMotion``.
2. Every stage move, Z and XY, absolute and relative, is bounded by the required ``posRangeUm`` and
   finite; a refusal leaves the stage where it was.
3. A light is switched off when it is adopted, and only reported ready when it reads back off.
"""
import hashlib
import math
from pathlib import Path

import pytest

from imswitch.pluginapi import DeviceConnectionState
from imswitch.imcontrol.model.SetupInfo import PositionerInfo, RS232Info
from imswitch_device_micromanager import _cfg_safety
from imswitch_device_micromanager._core import MMCoreHost, StartupMotionRefusedError
from imswitch_device_micromanager.core import MicroManagerCoreManager
from imswitch_device_micromanager.stage import MicroManagerStageManager
from mm_helpers import DEMO_CONFIG, RecordingCore

Z, XY = "Z", "XY"
STARTUP = "ConfigGroup,System,Startup,"


def demo_text(adapter_dir) -> str:
    return Path(adapter_dir, DEMO_CONFIG).read_text(encoding="utf-8")


def cfg_without_startup(adapter_dir) -> str:
    """The demo ``.cfg`` with its System/Startup preset taken out: nothing acts on a device at load."""
    return "\n".join(line for line in demo_text(adapter_dir).splitlines() if not line.startswith(STARTUP)) + "\n"


def write(tmp_path, name, text) -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_hub(adapter_dir, config, **properties):
    properties = {"adapterPaths": [adapter_dir], "configFile": config, **properties}
    return MicroManagerCoreManager(RS232Info(managerName="micromanager.core", managerProperties=properties), "MMCore")


# ---------------------------------------------------------- the .cfg reader (no core needed)
def test_the_reader_finds_the_startup_lines_of_the_demo_cfg(adapter_dir):
    lines = _cfg_safety.startup_lines(demo_text(adapter_dir))
    assert [(l.device, l.prop) for l in lines] == [
        ("Camera", "BitDepth"), ("Camera", "ScanMode"), ("Objective", "Label"), ("Camera", "Binning"),
        ("LED Shutter", "State Device")]                                  # the Core line is not a device
    assert all(l.source == "Startup preset" for l in lines)
    assert lines[2].text == "ConfigGroup,System,Startup,Objective,Label,Nikon 10X S Fluor"


@pytest.mark.parametrize("text, expected", [
    ("ConfigGroup,System,Startup,Z,Position,5,\n", [("Z", "Position")]),                # trailing comma: MMCore drops it
    ("ConfigGroup,System,,Startup,Z,Position,5\n", [("Z", "Position")]),                # empty field: MMCore drops it
    ("ConfigGroup,System,Startup,Z,Position,5\r,x\n", [("Z", "Position")]),            # cut at CR
    ("ConfigGroup,System,Startup,Z,Position,5\0,x\n", [("Z", "Position")]),            # cut at NUL
    ("Property,Core,Initialize,1,\nProperty,Z,Position,5,\n", [("Z", "Position")]),   # still seen as Initialize
    ("ConfigGroup,system,STARTUP,Z,Position,5\n", [("Z", "Position")]),                 # case is not a way round
    ("ConfigGroup,System,Startup,Z,Position\n", [("Z", "Position")]),                   # empty value
    ("ConfigGroup,Channel,FITC,Z,Position,5\n", []),                                    # another preset
    ("ConfigGroup,System,Startup\n", []),                                               # only declares the preset
    ("# ConfigGroup,System,Startup,Z,Position,5\n", []),                                # a comment
    ("Property,Core,Initialize,1\nProperty,Z,Position,5\n", [("Z", "Position")]),       # post-init property
    ("Property,Z,Position,5\nProperty,Core,Initialize,1\n", []),                        # pre-init: declares, moves nothing
    ("Property,Core,Initialize,1\nProperty,Core,Shutter,S\n", []),                      # a role, not a device
])
def test_the_reader_forms(text, expected):
    assert [(l.device, l.prop) for l in _cfg_safety.startup_lines(text)] == expected


def test_a_device_of_unknown_type_is_treated_as_risky():
    lines = _cfg_safety.startup_lines("ConfigGroup,System,Startup,Mystery,Power,5\n")
    (line, reason), = _cfg_safety.risky_lines(lines, {"Mystery": None})
    assert "type is unknown" in reason
    assert _cfg_safety.risky_lines(lines, {}) != []                                     # not declared at all: same


# ----------------------------------------------------- the hub refuses, with the real core
def test_the_demo_cfg_is_refused_by_default_and_the_message_names_the_lines(adapter_dir):
    hub = make_hub(adapter_dir, DEMO_CONFIG)
    try:
        assert not hub.isConnected and hub.connectionState is DeviceConnectionState.ERROR
        message = str(hub.connectionStatusDetails)
        assert "line 198" in message and "Objective" in message and "State device" in message
        assert "line 200" in message and "LED Shutter" in message and "Shutter device" in message
        assert "line 196" not in message                                                # the camera lines are fine
        assert "allowStartupMotion" in message
    finally:
        hub.finalize()


def test_allow_startup_motion_loads_it_and_keeps_the_sha_and_the_lines(adapter_dir):
    hub = make_hub(adapter_dir, DEMO_CONFIG, allowStartupMotion=True)
    try:
        assert hub.isConnected
        host = hub.host
        assert host.config_path == str(Path(adapter_dir, DEMO_CONFIG).resolve())
        assert len(host.config_sha256) == 64 and len(host.startup_lines) == 5
    finally:
        hub.finalize()


def test_a_cfg_that_moves_z_at_startup_is_refused_and_the_line_is_named(adapter_dir, tmp_path):
    cfg = write(tmp_path, "moves.cfg", cfg_without_startup(adapter_dir) + STARTUP + "Z,Position,50\n")
    hub = make_hub(adapter_dir, cfg)
    try:
        assert not hub.isConnected
        message = str(hub.connectionStatusDetails)
        last = len(Path(cfg).read_text(encoding="utf-8").splitlines())
        assert f"line {last}: {STARTUP}Z,Position,50" in message and "'Z' is a Stage device" in message
        assert "a stage would move" in message
    finally:
        hub.finalize()


def test_a_post_init_property_on_a_stage_is_refused_too(adapter_dir, tmp_path):
    text = cfg_without_startup(adapter_dir).replace("Property,Core,Initialize,1\n", "Property,Core,Initialize,1\nProperty,Z,Position,50\n")
    hub = make_hub(adapter_dir, write(tmp_path, "post.cfg", text))
    try:
        assert not hub.isConnected
        assert "Property,Z,Position,50" in str(hub.connectionStatusDetails)
    finally:
        hub.finalize()


def test_a_cfg_without_startup_motion_loads_without_the_flag(adapter_dir, tmp_path):
    hub = make_hub(adapter_dir, write(tmp_path, "clean.cfg", cfg_without_startup(adapter_dir)))
    try:
        assert hub.isConnected and hub.host.startup_lines == ()
    finally:
        hub.finalize()


def test_camera_only_startup_lines_are_not_motion(adapter_dir, tmp_path):
    text = cfg_without_startup(adapter_dir) + STARTUP + "Camera,Binning,2\n" + STARTUP + "Core,ChannelGroup,Channel\n"
    hub = make_hub(adapter_dir, write(tmp_path, "cam.cfg", text))
    try:
        assert hub.isConnected and len(hub.host.startup_lines) == 1
    finally:
        hub.finalize()


def test_the_same_check_runs_on_a_reconnect(adapter_dir, tmp_path):
    cfg = Path(write(tmp_path, "later.cfg", cfg_without_startup(adapter_dir)))
    hub = make_hub(adapter_dir, str(cfg))
    try:
        assert hub.isConnected
        cfg.write_text(cfg.read_text(encoding="utf-8") + STARTUP + "XY,Position,1\n", encoding="utf-8")   # edited since
        assert hub.reconnectTransport() is False
        assert not hub.isConnected and "XY" in str(hub.connectionStatusDetails) and "XYStage" in str(hub.connectionStatusDetails)
        cfg.write_text(cfg_without_startup(adapter_dir), encoding="utf-8")
        assert hub.reconnectTransport() is True and hub.isConnected
    finally:
        hub.finalize()


def test_a_file_that_changes_after_the_check_is_not_what_gets_loaded(adapter_dir, tmp_path, monkeypatch):
    """MMCore loads the checked bytes (a private copy), so a swap after the read changes nothing."""
    cfg = Path(write(tmp_path, "race.cfg", cfg_without_startup(adapter_dir)))
    host = MMCoreHost("race", config_file=str(cfg), adapter_paths=(adapter_dir,))
    real = Path.read_bytes

    def swapped(self):
        data = real(self)
        if self == cfg:                                            # after the checked read, the file changes
            self.write_text(self.read_text(encoding="utf-8") + STARTUP + "Z,Position,50\n", encoding="utf-8")
        return data

    monkeypatch.setattr(Path, "read_bytes", swapped)
    host.connect()
    try:
        assert host.core.getPosition(Z) == 0.0                     # the swapped-in line was never applied
        assert host.config_sha256 == sha256_of(real(cfg)[:len(cfg_without_startup(adapter_dir))])
    finally:
        host.shutdown()


def test_the_host_default_refuses(adapter_dir):
    host = MMCoreHost("default", config_file=DEMO_CONFIG, adapter_paths=(adapter_dir,))
    assert host.allow_startup_motion is False
    with pytest.raises(StartupMotionRefusedError, match="refused"):
        host.connect()
    assert not host.is_connected


def test_a_flag_that_is_not_a_boolean_counts_as_no(adapter_dir):
    hub = make_hub(adapter_dir, DEMO_CONFIG, allowStartupMotion="true")
    try:
        assert not hub.isConnected
    finally:
        hub.finalize()


# --------------------------------------------------------------- stages: required, bounded, finite
def positioner_info(axes, range_um="default", **properties):
    properties = {"rs232device": "MMCore", **properties}
    if range_um != "default" and range_um is not None:
        properties["posRangeUm"] = range_um
    return PositionerInfo(managerName="micromanager.stage", managerProperties=properties, axes=list(axes),
                          forPositioning=True)


@pytest.fixture
def hub(adapter_dir):
    h = make_hub(adapter_dir, DEMO_CONFIG, allowStartupMotion=True)
    yield h
    h.finalize()


def make_stage(hub, label, axes, range_um):
    info = positioner_info(axes, range_um, label=label)
    return MicroManagerStageManager(info, f"Stage-{label}", rs232sManager={"MMCore": hub})


def test_a_stage_without_posrangeum_does_not_load_and_says_what_to_add(hub):
    with pytest.raises(ValueError, match=r"managerProperties.posRangeUm is required.*for example \[-100, 100\]"):
        make_stage(hub, Z, ["Z"], None)
    with pytest.raises(ValueError, match=r"posRangeUm is required.*\"X\": \[-1000, 1000\]"):
        make_stage(hub, XY, ["X", "Y"], None)


@pytest.mark.parametrize("axes, label, bad", [
    (["Z"], Z, [5, 5]), (["Z"], Z, [10, 0]), (["Z"], Z, [0]), (["Z"], Z, [0, float("inf")]),
    (["Z"], Z, [float("nan"), 1]), (["Z"], Z, ["0", "1"]), (["Z"], Z, [True, 5]), (["Z"], Z, {"X": [0, 1]}),
    (["X", "Y"], XY, [0, 10]), (["X", "Y"], XY, {"X": [0, 10]}), (["X", "Y"], XY, {"X": [0, 10], "Y": [3, 3]}),
])
def test_a_malformed_range_does_not_load(hub, axes, label, bad):
    with pytest.raises(ValueError, match="posRangeUm"):
        make_stage(hub, label, axes, bad)


@pytest.mark.parametrize("target", [float("nan"), float("inf"), float("-inf"), 1000.5, -1000.5, 1e300])
def test_z_absolute_move_to_a_bad_target_is_refused_and_the_stage_stays(hub, target):
    core = hub.host.core
    stage = make_stage(hub, Z, ["Z"], [-1000, 1000])
    try:
        stage.setPosition(25.0, "Z")
        with pytest.raises(ValueError, match="move refused"):
            stage.setPosition(target, "Z")
        assert core.getPosition(Z) == 25.0 and stage.position["Z"] == 25.0           # unmoved, read back
    finally:
        stage.finalize()


@pytest.mark.parametrize("distance", [float("nan"), float("inf"), float("-inf"), 1000.0, -2000.0])
def test_z_relative_move_to_a_bad_target_is_refused_and_the_stage_stays(hub, distance):
    core = hub.host.core
    stage = make_stage(hub, Z, ["Z"], [-1000, 1000])
    try:
        stage.setPosition(25.0, "Z")
        with pytest.raises(ValueError, match="move refused"):
            stage.move(distance, "Z")
        assert core.getPosition(Z) == 25.0
    finally:
        stage.finalize()


def test_the_refusal_names_axis_target_and_range(hub):
    stage = make_stage(hub, Z, ["Z"], [-1000, 1000])
    try:
        with pytest.raises(ValueError, match=r"Stage-Z: move refused, axis Z: target 1500 um is outside posRangeUm \[-1000, 1000\] um"):
            stage.setPosition(1500.0, "Z")
        with pytest.raises(ValueError, match=r"target \(position 0 um \+ -2000 um\) -2000 um is outside"):
            stage.move(-2000.0, "Z")
        with pytest.raises(ValueError, match=r"requested distance is nan, not a finite number"):
            stage.move(math.nan, "Z")
    finally:
        stage.finalize()


def test_moves_inside_the_range_and_on_its_edges_go_through(hub):
    core = hub.host.core
    stage = make_stage(hub, Z, ["Z"], [-100, 100])
    try:
        stage.setPosition(100.0, "Z")
        assert core.getPosition(Z) == 100.0
        stage.setPosition(-100.0, "Z")
        stage.move(150.0, "Z")
        assert core.getPosition(Z) == 50.0
    finally:
        stage.finalize()


def test_xy_moves_are_bounded_per_axis_and_the_other_axis_is_not_touched(hub):
    core = hub.host.core
    stage = make_stage(hub, XY, ["X", "Y"], {"X": [-500, 500], "Y": [-100, 100]})
    try:
        stage.setPosition(200.0, "X")
        stage.setPosition(50.0, "Y")
        before = tuple(core.getXYPosition(XY))
        for call in (lambda: stage.setPosition(600.0, "X"), lambda: stage.setPosition(-101.0, "Y"),
                     lambda: stage.setPosition(math.nan, "X"), lambda: stage.setPosition(math.inf, "Y"),
                     lambda: stage.move(400.0, "X"), lambda: stage.move(60.0, "Y"),
                     lambda: stage.move(math.inf, "X"), lambda: stage.move(-math.inf, "Y")):
            with pytest.raises(ValueError, match="move refused"):
                call()
            assert tuple(core.getXYPosition(XY)) == before
        stage.move(100.0, "X")
        assert abs(core.getXYPosition(XY)[0] - 300.0) < 0.05 and abs(core.getXYPosition(XY)[1] - 50.0) < 0.05
    finally:
        stage.finalize()


def test_a_stage_standing_outside_its_range_can_be_moved_back_in(hub):
    core = hub.host.core
    core.setPosition(Z, 150.0)
    stage = make_stage(hub, Z, ["Z"], [-100, 100])
    try:
        with pytest.raises(ValueError, match="move refused"):
            stage.setPosition(300.0, "Z")                     # still outside: refused
        stage.setPosition(50.0, "Z")                          # the way back
        assert core.getPosition(Z) == 50.0
    finally:
        stage.finalize()


# ------------------------------------------- the reader reads the way MMCore reads (reviewer's counterexamples)
def host_for(adapter_dir, tmp_path, text, **kw):
    return MMCoreHost("cx", config_file=write(tmp_path, "cx.cfg", text), adapter_paths=(adapter_dir,), **kw)


MOVES_Z = [
    "ConfigGroup,System,,Startup,Z,Position,100\n",                 # empty field
    "ConfigGroup,System,Startup,Z,Position,100,\n",                 # trailing comma
    "ConfigGroup,System,Startup,Z,Position,100\0,x\n",             # NUL ends the line
    "ConfigGroup,System,Startup,Z,Position,100\r,x\n",             # CR ends the line
    ",ConfigGroup,System,Startup,Z,Position,100\n",                 # leading comma
    "Property,Core,Initialize,1,\nProperty,Z,Position,100,\n",     # post-init, trailing commas
]


@pytest.mark.parametrize("extra", MOVES_Z)
def test_startup_lines_hidden_by_mmcore_tolerance_are_refused_and_nothing_moves(adapter_dir, tmp_path, extra):
    text = cfg_without_startup(adapter_dir)
    if extra.startswith("Property,Core"):
        text = text.replace("Property,Core,Initialize,1\n", "")
    host = host_for(adapter_dir, tmp_path, text + extra)
    with pytest.raises(StartupMotionRefusedError, match="'Z' is a Stage device"):
        host.connect()
    assert not host.is_connected


@pytest.mark.parametrize("extra", MOVES_Z[:4])
def test_the_same_lines_really_move_the_stage_when_allowed(adapter_dir, tmp_path, extra):
    """Ground truth for the table above: MMCore applies each of these, so refusing them is right."""
    host = host_for(adapter_dir, tmp_path, cfg_without_startup(adapter_dir) + extra, allow_startup_motion=True)
    host.connect()
    try:
        assert host.core.getPosition(Z) == 100.0
    finally:
        host.shutdown()


@pytest.mark.parametrize("line, why", [
    ("Frobnicate,Z,1\n", "'Frobnicate' is not a command"),
    (" ConfigGroup,System,Startup,Z,Position,100\n", "' ConfigGroup' is not a command"),   # MMCore ignores it silently
    ("configgroup,System,Startup,Z,Position,100\n", "'configgroup' is not a command"),
    ("\ufeffProperty,Core,Initialize,0\n", "is not a command"),
    ("Equipment,Z,x\n", "'Equipment' is not a command"),
    ("ImageSynchro,Z,x\n", "'ImageSynchro' is not a command"),
    ("Device,Q,DemoCamera\n", "Device takes 4 fields, this line has 3"),
    ("Property,Z,Position,1,extra\n", "Property takes 3 or 4 fields, this line has 5"),
    ("ConfigGroup,G,P,Z\n", "ConfigGroup takes 2 or 5 or 6 fields"),
    ("Delay,Z\n", "Delay takes 3 fields"),
])
def test_a_line_that_is_not_a_known_command_with_a_fitting_count_refuses_the_file(adapter_dir, tmp_path, line, why):
    host = host_for(adapter_dir, tmp_path, cfg_without_startup(adapter_dir) + line)
    with pytest.raises(StartupMotionRefusedError, match="cannot be sure") as err:
        host.connect()
    assert why in str(err.value) and f"line {len(cfg_without_startup(adapter_dir).splitlines()) + 1}" in str(err.value)
    assert not host.is_connected


def test_unknown_lines_are_refused_even_with_allow_startup_motion(adapter_dir, tmp_path):
    host = host_for(adapter_dir, tmp_path, cfg_without_startup(adapter_dir) + "Frobnicate\n", allow_startup_motion=True)
    with pytest.raises(StartupMotionRefusedError, match="cannot be sure"):
        host.connect()


def test_every_known_command_count_is_what_mmcore_accepts(adapter_dir, tmp_path):
    """The table is read off MMCore 12.5.1: each accepted shape loads, a different count does not."""
    from imswitch_device_micromanager._cfg_safety import KNOWN_COMMANDS
    head = ("Property,Core,Initialize,0\nDevice,Z,DemoCamera,DStage\nDevice,Cam,DemoCamera,DCam\n"
            "Device,W,DemoCamera,DWheel\nProperty,Core,Initialize,1\n"
            "ConfigGroup,PixelSize_um,R,Z,Position,1\nConfigPixelSize,R,Z,Position,1\n")
    args = {"Device": "Q,DemoCamera,DHub", "Label": "W,0,Lab", "Property": "Z,Position,5", "Delay": "Z,5",
            "FocusDirection": "Z,1", "ConfigGroup": "G,P,Z,Position,5", "Config": "G,Z,Position,5",
            "ConfigPixelSize": "R2,Z,Position,5", "PixelSize_um": "R,0.5", "PixelSizeAffine": "R,1,0,0,0,1,0",
            "PixelSizeAngle_dxdz": "R,0.1", "PixelSizeAngle_dydz": "R,0.1", "PixelSizeOptimalZ_Um": "R,0.1",
            "Parent": "Z,Cam"}
    assert set(args) == set(KNOWN_COMMANDS)
    from pymmcore_plus import CMMCorePlus
    for command, counts in KNOWN_COMMANDS.items():
        shape = f"{command},{args[command]}"
        assert len(shape.split(",")) in counts, command
        for extra in (",x", ""):                                            # one field too many is rejected
            core = CMMCorePlus(mm_path=adapter_dir, adapter_paths=[adapter_dir])
            body = head + shape + extra + "\n"
            if command == "Device":                                             # devices are declared before Initialize,1
                body = head.replace("Property,Core,Initialize,1\n", shape + extra + "\nProperty,Core,Initialize,1\n")
            path = write(tmp_path, "t.cfg", body)
            if extra:
                with pytest.raises(Exception, match="Invalid configuration file line"):
                    core.loadSystemConfiguration(path)
            else:
                core.loadSystemConfiguration(path)
            core.unloadAllDevices()


@pytest.mark.parametrize("device_lines, startup, kind", [
    (["Device,Pump,DemoCamera,DPressurePump", "Parent,Pump,DHub"], "Pump,Imposed Pressure,50", "PressurePump"),
    (["Device,NT,NotificationTester,NTSyncProperty"], "NT,TestProperty,7", "Generic"),
    (["Device,Laser,NotificationTester,NTSyncProperty"], "Laser,TestProperty,1", "Generic"),
])
def test_startup_settings_on_devices_that_are_not_known_inert_are_refused_by_default(adapter_dir, tmp_path, device_lines, startup, kind):
    base = cfg_without_startup(adapter_dir).splitlines()
    at = base.index("Parent,Camera,DHub")
    text = "\n".join(base[:at] + device_lines + base[at:]) + "\n"
    for body in (STARTUP + startup, "Property," + startup):
        host = host_for(adapter_dir, tmp_path, text + body + "\n")
        with pytest.raises(StartupMotionRefusedError, match=f"is a {kind} device"):
            host.connect()


def test_generic_refusal_says_why(adapter_dir, tmp_path):
    base = cfg_without_startup(adapter_dir).splitlines()
    at = base.index("Parent,Camera,DHub")
    text = "\n".join(base[:at] + ["Device,NT,NotificationTester,NTSyncProperty"] + base[at:]) + "\n" + STARTUP + "NT,TestProperty,7\n"
    with pytest.raises(StartupMotionRefusedError, match="laser and controller adapters are often Generic"):
        host_for(adapter_dir, tmp_path, text).connect()


@pytest.mark.parametrize("prop", ["Trigger", "Output Mode", "StrobeEnable", "SyncMode", "Light Source", "LED", "Laser",
                                  "ShutterMode", "FanSpeed", "Cooling", "Pump",
                                  "Mode", "TriggerPolarity", "DigitalOut1", "Line 1 Source", "binning", "ScanMode",
                                  "TestProperty", "Aux"])           # names no deny-list would have guessed
def test_a_camera_property_that_is_not_a_plain_sensor_setting_is_refused(prop):
    (line, reason), = _cfg_safety.risky_lines(
        _cfg_safety.startup_lines(f"ConfigGroup,System,Startup,Camera,{prop},1\n"), {"Camera": "Camera"})
    assert "camera outputs and triggers can drive light sources" in reason


@pytest.mark.parametrize("prop", list(_cfg_safety.CAMERA_ALLOWED_PROPERTIES))
def test_the_allowed_camera_sensor_properties_are_let_through(prop):
    lines = _cfg_safety.startup_lines(f"ConfigGroup,System,Startup,Camera,{prop},1\n")
    assert _cfg_safety.risky_lines(lines, {"Camera": "Camera"}) == []


def test_a_demo_camera_output_like_property_in_a_cfg_refuses_the_file_unless_allowed(adapter_dir, tmp_path):
    """On the real demo core: DemoCamera has a 'TriggerDevice' property; a startup line for it is refused."""
    text = cfg_without_startup(adapter_dir) + STARTUP + "Camera,TriggerDevice,Anything\n"
    with pytest.raises(StartupMotionRefusedError, match="camera outputs and triggers can drive light sources"):
        host_for(adapter_dir, tmp_path, text).connect()
    host = host_for(adapter_dir, tmp_path, text, allow_startup_motion=True)
    host.connect()
    host.shutdown()


def test_camera_sensor_settings_and_image_processors_are_let_through():
    lines = _cfg_safety.startup_lines("ConfigGroup,System,Startup,Camera,Binning,2\n"
                                      "ConfigGroup,System,Startup,Proc,Anything,1\n")
    assert _cfg_safety.risky_lines(lines, {"Camera": "Camera", "Proc": "ImageProcessor"}) == []


def spy_on_loaded_path(monkeypatch):
    """The path MMCore was given for each load (read just before the reported path is put back to the lab file)."""
    loaded = []
    real = MMCoreHost._restore_reported_config_path

    def spy(core, config):
        loaded.append(core.systemConfigurationFile())
        return real(core, config)

    monkeypatch.setattr(MMCoreHost, "_restore_reported_config_path", staticmethod(spy))
    return loaded


def test_the_checked_bytes_are_the_loaded_bytes(adapter_dir, tmp_path, monkeypatch):
    """MMCore is handed a private copy of the bytes that were hashed and checked, never the original path."""
    cfg = write(tmp_path, "orig.cfg", cfg_without_startup(adapter_dir))
    host = MMCoreHost("bytes", config_file=cfg, adapter_paths=(adapter_dir,))
    seen = {}
    import shutil
    real = shutil.rmtree

    def spy(folder, *args, **kwargs):                  # the copy is read just before it is removed
        copy = Path(folder, "checked.cfg")
        seen["path"], seen["sha"] = str(copy), sha256_of(copy.read_bytes())
        return real(folder, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", spy)
    loaded = spy_on_loaded_path(monkeypatch)
    host.connect()
    try:
        assert seen["path"] != cfg and seen["sha"] == host.config_sha256 == sha256_of(Path(cfg).read_bytes())
        assert not Path(seen["path"]).exists()                              # the private copy is removed again
        assert loaded == [seen["path"]]                                     # and it is what MMCore loaded
        assert host.config_path == str(Path(cfg).resolve())
    finally:
        host.shutdown()


def test_a_directory_or_missing_cfg_is_not_found(adapter_dir, tmp_path):
    from imswitch_device_micromanager._core import MMConfigFileNotFoundError
    for name in (str(tmp_path / "nope.cfg"), str(tmp_path)):
        with pytest.raises(MMConfigFileNotFoundError):
            MMCoreHost("nf", config_file=name, adapter_paths=(adapter_dir,)).connect()


# ------------------------------- the value that was checked is the value that is sent (relative moves)
def test_a_relative_z_move_is_sent_as_the_absolute_target_that_was_checked(hub):
    stage = make_stage(hub, Z, ["Z"], [-100, 100])
    try:
        stage.setPosition(25.0, "Z")
        recording = RecordingCore(hub.host.core)
        hub.host._core = recording
        stage.move(10.0, "Z")
        assert recording.sent == [("setPosition", (Z, 35.0))]                       # absolute, = 25 + 10, never relative
        assert hub.host._core.getPosition(Z) == 35.0
    finally:
        hub.host._core = recording._real
        stage.finalize()


def test_a_relative_xy_move_is_sent_as_the_absolute_target_and_the_other_axis_is_held(hub):
    stage = make_stage(hub, XY, ["X", "Y"], {"X": [-500, 500], "Y": [-100, 100]})
    try:
        stage.setPosition(200.0, "X")
        stage.setPosition(50.0, "Y")
        x0, y0 = hub.host.core.getXYPosition(XY)
        recording = RecordingCore(hub.host.core)
        hub.host._core = recording
        stage.move(100.0, "X")
        x_mid, y_mid = hub.host.core.getXYPosition(XY)                   # the demo stage quantises its position
        stage.move(-20.0, "Y")
        (n1, (_, x1, y1)), (n2, (_, x2, y2)) = recording.sent
        assert (n1, n2) == ("setXYPosition", "setXYPosition")
        assert (x1, y1) == (x0 + 100.0, y0) and (x2, y2) == (x_mid, y_mid - 20.0)
        assert not any(name.startswith("setRelative") for name, _ in recording.sent)
    finally:
        hub.host._core = recording._real
        stage.finalize()


# ---------------------------------------------------- N1: the declaration in force, and MMCore's line limit
CFG_HEAD = "Device,Z,DemoCamera,DStage\nDevice,Cam,DemoCamera,DCam\nProperty,Core,Initialize,1\n"


def test_mmcore_stops_reading_at_the_measured_line_limit(adapter_dir, tmp_path):
    """Ground truth for ``MMCORE_LINE_LIMIT`` on the real core: 4099 bytes are read, 4100 stop the reading."""
    from pymmcore_plus import CMMCorePlus

    def z_after(line):
        core = CMMCorePlus(adapter_paths=[adapter_dir])
        core.loadSystemConfiguration(write(tmp_path, "limit.cfg", CFG_HEAD + line + "\nProperty,Z,Position,3\n"))
        try:
            return core.getPosition(Z)
        finally:
            core.unloadAllDevices()

    assert z_after("#" + "x" * 4098) == 3.0                    # 4099 bytes: read on
    assert z_after("#" + "x" * 4099) == 0.0                    # 4100 bytes: MMCore stops, silently
    assert _cfg_safety.MMCORE_LINE_LIMIT == 4100


@pytest.mark.parametrize("allow", [False, True])
def test_a_line_at_mmcores_limit_refuses_the_file_and_names_the_line(adapter_dir, tmp_path, allow):
    """Reviewer's counterexample A: the line after the long one is never run by MMCore, but was typed by the checker."""
    text = CFG_HEAD + "Property,Z,Position,100\nConfigGroup," + "x" * 4100 + "\nDevice,Z,DemoCamera,DCam\n"
    host = host_for(adapter_dir, tmp_path, text, allow_startup_motion=allow)
    with pytest.raises(StartupMotionRefusedError, match=r"line 5 has 4112 bytes") as err:
        host.connect()
    assert "stops reading" in str(err.value) and not host.is_connected
    # a CRLF file is cut one byte earlier in text terms
    crlf = (CFG_HEAD + "#" + "x" * 4098 + "\nProperty,Z,Position,3\n").replace("\n", "\r\n")
    with pytest.raises(StartupMotionRefusedError, match="line 4 has 4100 bytes"):
        host_for(adapter_dir, tmp_path, crlf).connect()


def test_a_line_just_below_the_limit_is_loaded(adapter_dir, tmp_path):
    host = host_for(adapter_dir, tmp_path, CFG_HEAD + "#" + "x" * 4098 + "\nProperty,Z,Position,3\n", allow_startup_motion=True)
    host.connect()
    try:
        assert host.core.getPosition(Z) == 3.0
    finally:
        host.shutdown()


@pytest.mark.parametrize("extra, why", [
    ("Device,Z,DemoCamera,DCam\n", r"'Z' is already declared on line 1"),
    ("Property,Z,Position,100\nProperty,Core,Initialize,0\nDevice,Z,DemoCamera,DCam\nDevice,Cam,DemoCamera,DCam\n"
     "Property,Core,Initialize,1\n", r"Initialize,0 after Initialize,1"),
    ("Property,Core,Initialize,0\n", r"unloads the devices"),
    ("Device,z,DemoCamera,DCam\n", r"'z' is already declared on line 1"),
])
@pytest.mark.parametrize("allow", [False, True])
def test_a_label_declared_twice_or_an_unload_after_initialising_refuses_the_file(adapter_dir, tmp_path, extra, why, allow):
    """Reviewer's counterexample B: MMCore acts on the declaration in force; the checker read the last one."""
    host = host_for(adapter_dir, tmp_path, CFG_HEAD + extra, allow_startup_motion=allow)
    with pytest.raises(StartupMotionRefusedError, match=why):
        host.connect()
    assert not host.is_connected


def test_initialize_zero_before_the_first_initialize_is_still_a_plain_file(adapter_dir, tmp_path):
    host = host_for(adapter_dir, tmp_path, "Property,Core,Initialize,0\n" + CFG_HEAD)
    host.connect()
    host.shutdown()


def test_a_startup_line_is_typed_by_the_declaration_in_force_at_that_line():
    text = ("Device,Z,DemoCamera,DStage\nProperty,Core,Initialize,1\nProperty,Z,Position,1\n"
            "Property,Core,Initialize,0\nDevice,Z,DemoCamera,DCam\nProperty,Core,Initialize,1\nProperty,Z,Binning,2\n")
    first, second = _cfg_safety.startup_lines(text)
    assert first.declared == ("DemoCamera", "DStage") and second.declared == ("DemoCamera", "DCam")
    declared = {("DemoCamera", "DStage"): "Stage", ("DemoCamera", "DCam"): "Camera"}
    types = {"Z": "Camera"}                                         # what a last-line reader would say for both
    assert [line.number for line, _ in _cfg_safety.risky_lines([first, second], types, declared)] == [3]


# ------------------------------------------- SF-c: the copy MMCore loads lives in a folder with an ASCII path
def test_the_scratch_folder_is_the_temp_folder_when_its_path_is_ascii(tmp_path):
    from imswitch_device_micromanager._core import ascii_scratch_dir
    folder = ascii_scratch_dir(tmp_path)
    try:
        assert folder.isascii() and Path(folder).is_dir() and Path(folder).name.startswith("imswitch-mm-cfg-")
        assert (Path(folder).stat().st_mode & 0o777) == 0o700
    finally:
        Path(folder).rmdir()


def test_a_non_ascii_temp_folder_falls_back_to_a_private_folder_next_to_the_cfg(tmp_path):
    import tempfile
    from imswitch_device_micromanager._core import ascii_scratch_dir
    umlaut = tmp_path / "Jürgen"
    umlaut.mkdir()
    made = []

    def make_temp(prefix):
        made.append(tempfile.mkdtemp(prefix=prefix, dir=umlaut))
        return made[-1]

    folder = ascii_scratch_dir(tmp_path, make_temp=make_temp, pid=4242)
    try:
        assert folder.isascii() and Path(folder).parent == tmp_path
        assert Path(folder).name.startswith(".imswitch-cfg-check-4242") and (Path(folder).stat().st_mode & 0o777) == 0o700
        assert not Path(made[0]).exists()                          # the non-ASCII one was removed again
    finally:
        Path(folder).rmdir()


def test_with_no_ascii_folder_available_the_load_is_refused_with_the_reason(tmp_path):
    import tempfile
    from imswitch_device_micromanager._core import MMCoreHostError, ascii_scratch_dir
    umlaut = tmp_path / "Jürgen"
    umlaut.mkdir()
    with pytest.raises(MMCoreHostError, match=r"not ASCII.*the folder of the \.cfg .* is not ASCII.*Set TMPDIR"):
        ascii_scratch_dir(umlaut, make_temp=lambda prefix: tempfile.mkdtemp(prefix=prefix, dir=umlaut))


def test_the_load_hands_mmcore_an_ascii_path_and_cleans_up(adapter_dir, tmp_path, monkeypatch):
    import tempfile
    umlaut = tmp_path / "Jürgen"
    umlaut.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(umlaut))           # what a user name with an umlaut does to TMPDIR
    cfg = write(tmp_path, "ascii.cfg", cfg_without_startup(adapter_dir))
    host = MMCoreHost("asc", config_file=cfg, adapter_paths=(adapter_dir,))
    loaded = spy_on_loaded_path(monkeypatch)
    host.connect()
    try:
        assert len(loaded) == 1 and loaded[0].isascii() and ".imswitch-cfg-check-" in loaded[0]
        assert not Path(loaded[0]).parent.exists() and list(tmp_path.glob(".imswitch-cfg-check-*")) == []
        assert list(umlaut.iterdir()) == []
    finally:
        host.shutdown()


def test_the_core_reports_the_lab_cfg_not_the_private_copy(adapter_dir, tmp_path):
    cfg = write(tmp_path, "lab.cfg", cfg_without_startup(adapter_dir))
    host = MMCoreHost("rep", config_file=cfg, adapter_paths=(adapter_dir,))
    host.connect()
    try:
        assert host.core.systemConfigurationFile() == str(Path(cfg).resolve()) == host.config_path
    finally:
        host.shutdown()


# ------------------------------- third review, SF3: the ASCII check looks at the path pymmcore-plus passes on (resolved)
def _symlink_or_skip(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks cannot be made here")


def test_an_ascii_temp_folder_that_resolves_to_a_non_ascii_path_is_not_used(tmp_path):
    import tempfile
    from imswitch_device_micromanager._core import ascii_scratch_dir
    umlaut = tmp_path / "Jürgen"
    umlaut.mkdir()
    link = tmp_path / "tmp-link"
    _symlink_or_skip(link, umlaut)
    folder = ascii_scratch_dir(tmp_path, make_temp=lambda prefix: tempfile.mkdtemp(prefix=prefix, dir=link), pid=7)
    try:
        assert folder.isascii() and Path(folder).parent == tmp_path and Path(folder).name.startswith(".imswitch-cfg-check-7")
        assert list(umlaut.iterdir()) == []                         # the temp folder behind the link was removed again
    finally:
        Path(folder).rmdir()


def test_a_cfg_folder_that_resolves_to_a_non_ascii_path_is_refused(tmp_path):
    import tempfile
    from imswitch_device_micromanager._core import MMCoreHostError, ascii_scratch_dir
    umlaut = tmp_path / "Jürgen"
    umlaut.mkdir()
    link = tmp_path / "cfg-link"
    _symlink_or_skip(link, umlaut)
    with pytest.raises(MMCoreHostError, match=r"the folder of the \.cfg '.*Jürgen' is not ASCII.*Set TMPDIR"):
        ascii_scratch_dir(link, make_temp=lambda prefix: tempfile.mkdtemp(prefix=prefix, dir=umlaut))
    assert list(umlaut.iterdir()) == []


# ------------------------------- third review, SF4: every startup line is logged, the refusal says where
class _ListLogger:
    def __init__(self):
        self.records = []

    def _log(self, level, msg, *args):
        self.records.append((level, msg % args if args else msg))

    def debug(self, msg, *args, **kw): self._log("debug", msg, *args)
    def info(self, msg, *args, **kw): self._log("info", msg, *args)
    def warning(self, msg, *args, **kw): self._log("warning", msg, *args)
    def error(self, msg, *args, **kw): self._log("error", msg, *args)
    def exception(self, msg, *args, **kw): self._log("error", msg, *args)


def _cfg_with_many_startup_lines(adapter_dir, tmp_path, extra=9):
    text = demo_text(adapter_dir).rstrip("\n") + "\n"
    text += "".join(f"{STARTUP}LED Shutter,State Device,LED\n" for _ in range(extra))
    return write(tmp_path, "many.cfg", text)


def test_allow_startup_motion_logs_every_startup_line_not_the_first_six(adapter_dir, tmp_path):
    logger = _ListLogger()
    host = MMCoreHost("many", config_file=_cfg_with_many_startup_lines(adapter_dir, tmp_path),
                      adapter_paths=(adapter_dir,), allow_startup_motion=True, logger=logger)
    host.connect()
    try:
        warning, = [text for level, text in logger.records if level == "warning" and "allowStartupMotion" in text]
        assert f"{len(host.startup_lines)} startup line(s)" in warning and len(host.startup_lines) == 14
        assert all(str(line) in warning for line in host.startup_lines)
        assert warning.count("LED Shutter") >= 10                    # the nine extra lines and the demo's own
    finally:
        host.shutdown()


def test_the_startup_refusal_says_how_many_lines_there_are_and_logs_all_of_them(adapter_dir, tmp_path):
    logger = _ListLogger()
    host = MMCoreHost("many", config_file=_cfg_with_many_startup_lines(adapter_dir, tmp_path),
                      adapter_paths=(adapter_dir,), logger=logger)
    with pytest.raises(StartupMotionRefusedError, match=r"and \d+ more \(\d+ lines in all; the full list is in the ImSwitch2 log"):
        host.connect()
    full, = [text for level, text in logger.records if level == "error" and "all " in text and "risky startup line" in text]
    assert full.count("State Device") >= 10
