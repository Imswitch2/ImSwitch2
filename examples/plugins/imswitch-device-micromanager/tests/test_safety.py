"""The safety rules of the bridge, on the real MMCore with Micro-Manager's demo adapters.

Nothing here touches hardware: MMCore loads the demo adapters' simulated devices.

1. A ``.cfg`` whose Startup preset (or post-init property) acts on a stage, shutter, filter wheel or
   output is refused before MMCore loads it, at start and at reconnect, unless the hub says
   ``allowStartupMotion``.
2. Every stage move, Z and XY, absolute and relative, is bounded by the required ``posRangeUm`` and
   finite; a refusal leaves the stage where it was.
3. A light is switched off when it is adopted, and only reported ready when it reads back off.
"""
import math
from pathlib import Path

import pytest

from imswitch.pluginapi import DeviceConnectionState
from imswitch.imcontrol.model.SetupInfo import PositionerInfo, RS232Info
from imswitch_device_micromanager import _cfg_safety
from imswitch_device_micromanager._core import MMCoreHost, StartupMotionRefusedError
from imswitch_device_micromanager.core import MicroManagerCoreManager
from imswitch_device_micromanager.stage import MicroManagerStageManager
from mm_helpers import DEMO_CONFIG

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
    ("Config,System,Startup,Z,Position,5\n", [("Z", "Position")]),                      # the older spelling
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


def test_a_file_that_changes_between_the_check_and_the_load_is_not_loaded(adapter_dir, tmp_path, monkeypatch):
    cfg = Path(write(tmp_path, "race.cfg", cfg_without_startup(adapter_dir)))
    host = MMCoreHost("race", config_file=str(cfg), adapter_paths=(adapter_dir,))
    reads = {"n": 0}
    real = Path.read_bytes

    def swapped(self):
        data = real(self)
        if self == cfg:
            reads["n"] += 1
            if reads["n"] == 1:                                    # after the checked read, the file changes
                self.write_text(self.read_text(encoding="utf-8") + STARTUP + "Z,Position,50\n", encoding="utf-8")
        return data

    monkeypatch.setattr(Path, "read_bytes", swapped)
    with pytest.raises(StartupMotionRefusedError, match="changed while it was being checked"):
        host.connect()
    assert not host.is_connected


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
