"""The role model on the real demo microscope: the Micro-Manager demo adapters through ImSwitch2's own app.

One headless ImControl boots on the plugin's demo template (a real MMCore, DemoCamera devices, no
hardware) and the tests act as the roles of a lab do:

* the operator records 30 frames: the recording must say what produced them (provenance);
* the person who edits the hardware ``.cfg``: a different file is a different hash, and a ``.cfg``
  that moves a stage at startup is refused;
* the person who drives the stage: NaN, inf and out-of-range moves are refused and the stage stays;
* the person who switches light: the lights are off after adoption, whatever the ``.cfg`` left open.

Run it serially (it shares one app, like ``test_e2e_app.py``). Skips itself where pymmcore-plus or
mm-test-adapters is missing (``conftest.py`` does the import checks).
"""
import hashlib
import json
import math
import os
from importlib import metadata
from pathlib import Path

import pytest

import e2e_helpers as helpers

pytest.importorskip("pymmcore_plus")
pytest.importorskip("mm_test_adapters")
pytest.importorskip("h5py")

FRAMES = 30
EXPOSURE_MS = 5
PROVENANCE_KEYS = [
    "MM core version", "MM device API version", "MM module API version", "pymmcore version",
    "pymmcore-plus version", "imswitch-device-micromanager version", "MM adapter library", "MM device name",
    "MM device description", "MM adapter library path", "MM adapter library sha256", "MM cfg path",
    "MM cfg sha256", "MM pre-init properties", "MM system state", "MM system state source", "MM system state captured", "MM system state note",
    "MM adapter library identified by"]


@pytest.fixture(scope="module", autouse=True)
def _serial_only():
    if os.environ.get("PYTEST_XDIST_WORKER"):
        pytest.skip("shares one app between tests; run it serially")


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    scratch = tmp_path_factory.mktemp("role-model")
    app = helpers.boot(scratch, move_user_files=True)
    app.scratch = scratch
    try:
        yield app
    finally:
        app.close()


def sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def recorded_attributes(path, detector="Camera"):
    """The ``Detector:<detector>:<key>`` shared attributes of a recording, as ``{key: text}``."""
    import h5py

    with h5py.File(path, "r") as h5:
        group = h5[f"{detector}/metadata/Detector"]
        return {k.split(":", 1)[1]: (v.decode() if isinstance(v, bytes) else str(v))
                for k, v in group.attrs.items() if k.startswith(f"{detector}:")}


# ------------------------------------------------------ (a) a recording carries its provenance
def test_a_30_frame_recording_carries_the_provenance_and_the_system_state(booted):
    camera = booted.master.detectorsManager["Camera"]
    camera.setParameter("Exposure", EXPOSURE_MS)
    path = helpers.record_frames(booted, booted.scratch / "rec", "prov", FRAMES)
    data, committed, complete = helpers.read_recording(path)
    assert data.shape[0] == FRAMES and committed == FRAMES and complete == 1

    attrs = recorded_attributes(path)
    missing = [key for key in PROVENANCE_KEYS if key not in attrs]
    assert not missing, f"missing from the recording: {missing}; it has {sorted(attrs)}"

    host = booted.hub.host
    assert attrs["MM core version"].startswith("MMCore version ")
    assert attrs["MM device API version"].startswith("Device API version ")
    assert attrs["MM module API version"].startswith("Module API version ")
    assert attrs["pymmcore version"] == metadata.version("pymmcore")
    assert attrs["pymmcore-plus version"] == metadata.version("pymmcore-plus")
    assert attrs["imswitch-device-micromanager version"] == metadata.version("imswitch-device-micromanager")
    assert (attrs["MM adapter library"], attrs["MM device name"], attrs["MM device description"]) == (
        "DemoCamera", "DCam", "Demo camera")

    library = Path(attrs["MM adapter library path"])
    assert library.is_file() and "mmgr_dal_DemoCamera" in library.name
    assert attrs["MM adapter library sha256"] == sha256(library)

    cfg = Path(attrs["MM cfg path"])
    assert cfg.name == "MMConfig_demo.cfg" and attrs["MM cfg sha256"] == sha256(cfg) == host.config_sha256

    assert json.loads(attrs["MM pre-init properties"]) == {"MaximumExposureMs": "10000.0000"}
    state = json.loads(attrs["MM system state"])
    assert state["Camera"]["Exposure"] and "Z" in state and "XY" in state       # every device of the core
    assert attrs["MM system state captured"].endswith("Z") and attrs["MM system state source"] == "cache"
    assert attrs["MM adapter library identified by"].startswith("adapter search path order")


def test_every_bridged_manager_carries_the_provenance(booted):
    master = booted.master
    managers = {"Camera": master.detectorsManager["Camera"], "Z": master.positionersManager["Z"],
                "XY": master.positionersManager["XY"], "LED": master.lasersManager["LED"],
                "WhiteLight": master.flipMirrorsManager["WhiteLight"]}
    expected = {"Camera": "DemoCamera/DCam", "Z": "DemoCamera/DStage", "XY": "DemoCamera/DXYStage",
                "LED": "Utilities/State Device Shutter", "WhiteLight": "DemoCamera/DShutter"}
    for name, manager in managers.items():
        attrs = manager.recordingAttributes
        assert f"{attrs['MM adapter library']}/{attrs['MM device name']}" == expected[name], name
        assert len(attrs["MM adapter library sha256"]) == 64 and len(attrs["MM cfg sha256"]) == 64, name
        assert attrs["MM core version"].startswith("MMCore version"), name


# ---------------------------------------------------- (b) an edited .cfg is another hash
def test_an_edited_copy_of_the_demo_cfg_changes_the_cfg_sha256(tmp_path, adapter_dir):
    from imswitch.imcontrol.model.SetupInfo import RS232Info
    from imswitch_device_micromanager.core import MicroManagerCoreManager

    original = Path(adapter_dir, "MMConfig_demo.cfg")
    edited = tmp_path / "edited.cfg"
    edited.write_text(original.read_text(encoding="utf-8") + "# edited by the lab\n", encoding="utf-8")
    seen = {}
    for name, cfg in (("original", original), ("edited", edited)):
        hub = MicroManagerCoreManager(RS232Info(managerName="micromanager.core", managerProperties={
            "adapterPaths": [adapter_dir], "configFile": str(cfg), "allowStartupMotion": True}), "MMCore")
        try:
            assert hub.isConnected
            seen[name] = hub.host.config_sha256
        finally:
            hub.finalize()
    assert seen["original"] == sha256(original) and seen["edited"] == sha256(edited)
    assert seen["original"] != seen["edited"]


# ----------------------------------------------- (c) the stage refuses what it cannot take
@pytest.mark.parametrize("target", [math.nan, math.inf, -math.inf, 1000.1, -1000.1])
def test_z_refuses_nan_inf_and_out_of_range_and_reads_back_where_it_was(booted, target):
    z = booted.master.positionersManager["Z"]
    core = booted.hub.host.core
    z.setPosition(12.5, "Z")
    with pytest.raises(ValueError, match="move refused"):
        z.setPosition(target, "Z")
    assert core.getPosition("Z") == 12.5 and z.position["Z"] == 12.5
    z.updatePosition()
    assert z.position["Z"] == 12.5


def test_z_relative_moves_are_refused_the_same_way(booted):
    z = booted.master.positionersManager["Z"]
    core = booted.hub.host.core
    z.setPosition(0.0, "Z")
    for distance in (math.nan, math.inf, 5000.0):
        with pytest.raises(ValueError, match="move refused"):
            z.move(distance, "Z")
        assert core.getPosition("Z") == 0.0
    z.move(10.0, "Z")                                          # inside the range: goes through
    assert core.getPosition("Z") == 10.0


# --------------------------------------- (d) a .cfg that moves Z at startup is refused, by line
def test_a_cfg_whose_startup_preset_moves_z_is_refused_in_the_app_and_names_the_line(tmp_path, adapter_dir):
    original = Path(adapter_dir, "MMConfig_demo.cfg").read_text(encoding="utf-8")
    cfg = tmp_path / "moves_z.cfg"
    cfg.write_text(original + "ConfigGroup,System,Startup,Z,Position,50\n", encoding="utf-8")
    line_number = len(cfg.read_text(encoding="utf-8").splitlines())
    setup = helpers.template_json()
    setup["rs232devices"]["MMCore"]["managerProperties"]["configFile"] = str(cfg)
    setup["rs232devices"]["MMCore"]["managerProperties"]["allowStartupMotion"] = False
    setup_path = tmp_path / "setup.json"
    setup_path.write_text(json.dumps(setup), encoding="utf-8")
    app = helpers.boot(tmp_path / "home", move_user_files=True, setup=setup_path)
    try:
        hub = app.hub
        assert not hub.isConnected
        message = str(hub.connectionStatusDetails)
        assert f"line {line_number}: ConfigGroup,System,Startup,Z,Position,50" in message
        assert "'Z' is a Stage device" in message and "allowStartupMotion" in message
        assert not app.master.detectorsManager["Camera"].backendIsReal       # nothing was loaded
    finally:
        app.close()


# --------------------------------------------- (e) lights read back off after adoption
def test_the_led_and_the_white_light_shutter_read_back_off_after_adoption(booted):
    from imswitch.pluginapi import DeviceConnectionState

    master, core = booted.master, booted.hub.host.core
    led, white = master.lasersManager["LED"], master.flipMirrorsManager["WhiteLight"]
    # the demo .cfg leaves the White Light Shutter open (Property,Core,Shutter ... AutoShutter 1);
    # adoption closed it and the device itself says so
    assert core.getShutterOpen("LED Shutter") is False and core.getShutterOpen("White Light Shutter") is False
    assert led.connectionState is DeviceConnectionState.CONNECTED and led._ready
    assert white.connectionState is DeviceConnectionState.CONNECTED and white.get_state() == 0
