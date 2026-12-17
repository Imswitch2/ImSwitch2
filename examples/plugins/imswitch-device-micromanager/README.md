# imswitch-device-micromanager

Micro-Manager device bridge for ImSwitch2, built on
[`pymmcore-plus`](https://github.com/pymmcore-plus/pymmcore-plus): a camera, stage,
light or multi-position switch that a Micro-Manager device adapter can drive becomes an
ordinary ImSwitch2 detector, positioner, laser or flip mirror, and a converter turns an
existing Micro-Manager hardware configuration (`*.cfg`) into a setup-file skeleton. The
plugin needs no change to the ImSwitch2 core and runs on the real MMCore, with
Micro-Manager's own demo adapters when there is no hardware.

This file is the package overview, the install notes, the test instructions and the rig checklist. The
reference (every setup field, the safety rules, the provenance keys, the converter, the limits,
troubleshooting) is [`docs/devices/micromanager.rst`](../../../docs/devices/micromanager.rst) in the
ImSwitch2 repository.

## What the package contains

| Contribution id | Setup section | Class | Presents a Micro-Manager ... as |
|---|---|---|---|
| `micromanager.core` | `rs232devices` | `MicroManagerCoreManager` | the shared MMCore hub: owns the one `CMMCorePlus`, its circular buffer and the frame drain thread |
| `micromanager.camera` | `detectors` | `MicroManagerCameraManager` | Camera, as a detector (mono only) |
| `micromanager.stage` | `positioners` | `MicroManagerStageManager` | Stage (one axis) or XYStage (axes `X`, `Y`), as a positioner |
| `micromanager.light` | `lasers` | `MicroManagerLightManager` | Shutter, State device position or two-valued property, as an on/off light with an optional numeric power property |
| `micromanager.flip-mirror` | `flipMirrors` | `MicroManagerFlipMirrorManager` | State device with exactly two positions (flip mount, light path), or a Shutter as a two-state switch, as a flip mirror (a wheel or turret with more positions is refused) |

Besides the managers: the converter (`python -m imswitch_device_micromanager convert`),
a JSON schema per manager for the config editor (`src/imswitch_device_micromanager/schemas/`),
and a bootable setup template for the demo devices
(`src/imswitch_device_micromanager/setup_templates/demo_scope.json`).

Every bridged device names the hub in `managerProperties.rs232device`. A device is brought in
either from the `.cfg` the hub loads (`label` names a device in it) or inline (`adapter` and
`device` load just that device). The hub never lets a startup failure escape: a missing
install, missing adapters or a bad `.cfg` becomes an error status carrying Micro-Manager's
message, and the devices that depend on it start in the same state.

```json
"rs232devices": {
  "MMCore": {
    "managerName": "micromanager.core",
    "managerProperties": {"configFile": "~/MMConfig_scope.cfg"}
  }
},
"detectors": {
  "Camera": {
    "managerName": "micromanager.camera",
    "managerProperties": {"rs232device": "MMCore", "label": "Camera"},
    "forAcquisition": true
  }
}
```

### How frames reach ImSwitch2

MMCore has a single circular buffer for all cameras, clears it whenever a sequence starts or
a ROI is set, and does not check that two cameras deliver equally sized frames. The hub
(`MMCoreHost` in `_core.py`) therefore owns the buffer: one drain thread pops with
`popNextImageAndMD` into bounded per-camera queues, sequences run with `stopOnOverflow=True`,
and an overflow or a sequence that ends by itself becomes a fault that the next chunk read
raises, so a recording that lost frames fails instead of finishing short. A second camera
starts only with the frame shape and pixel type of the one already streaming, and no camera
starts or changes its ROI while another running camera is being recorded.

### Limits

- **Mono cameras only.** Colour cameras are refused.
- **One buffer: equal frame sizes** for cameras that stream at the same time.
- **Lights are not scan-gated**: there is no TTL path and no modulation; stages have no analog
  scan line. Scanning stays with ImSwitch2's native waveform generation.
- **Python 3.11 or newer**, so no installer build yet (the installers bundle 3.10).
- **Not validated on a rig yet**: everything is verified against the real MMCore with the demo
  adapters only. The Windows vendor-DLL case (an adapter whose SDK DLLs live outside the adapter
  folder) is unmeasured.

## Install

The plugin needs **Python 3.11 or newer** (`pymmcore` does not support 3.10), while ImSwitch2
itself still supports 3.10 and the Windows and macOS installers bundle 3.10, so installer users
cannot load it yet. It is not published on PyPI. Install ImSwitch2 from source into a Python
3.11 or newer environment, then the plugin from this folder (run from the repository root):

```
pip install -e ".[test]"                                                  # ImSwitch2 itself
pip install -e "examples/plugins/imswitch-device-micromanager[test]"
```

The plugin depends on `imswitch2>=0.1` and `pymmcore-plus>=0.18,<0.19`. The `test` extra adds
`mm-test-adapters`, `pytest` and `jsonschema`; leave it out on a rig that uses real adapters
only. `pymmcore-plus` pulls in `ome-writers` and `tensorstore`, so the install is larger than
that of the other plugins.

Which device adapters exist depends on the platform. Micro-Manager's own nightly builds exist for
Windows x64 and Intel macOS only:

| Platform | Real hardware adapters | Hardware-free demo adapters |
|---|---|---|
| Windows x64 | `mmcore install` (downloads the nightly that matches the device interface version of `pymmcore`) | `pip install mm-test-adapters` |
| macOS Intel | `mmcore install` | `pip install mm-test-adapters` |
| macOS Apple Silicon | none: Micro-Manager publishes no arm64 adapters | `pip install mm-test-adapters` |
| Linux x64 | none: there are no Micro-Manager nightlies for Linux | `pip install mm-test-adapters` |

`mmcore` is the command line of `pymmcore-plus` and is installed with the plugin: `mmcore install`
downloads the matching Micro-Manager adapters into a per-user folder, `mmcore list` shows the
installs it knows, and `mmcore --version` shows the device interface version the adapters must
match. `mm-test-adapters` ships the real MMCore `DemoCamera`, `Utilities` and `SequenceTester`
adapters and `MMConfig_demo.cfg`.

**Which adapters the hub uses**, in this order: the `adapterPaths` list of the hub's
`managerProperties`; the `MICROMANAGER_PATH` environment variable (the folder of a Micro-Manager
install); whatever `pymmcore-plus` finds on its own (which falls back to the `mm-test-adapters`
demo adapters). The hub logs the folder it chose.

## Try it without hardware

`setup_templates/demo_scope.json` is a complete, bootable setup for the demo devices: the hub, a
`Camera` (a `DemoCamera`, 512 x 512, 16 bit), a `Z` stage, a homeable `XY` stage, an `LED` light,
a `WhiteLight` flip mirror. It
needs `mm-test-adapters` next to the plugin.

```
python -c "import shutil, pathlib, imswitch_device_micromanager as m; shutil.copy(pathlib.Path(m.__file__).parent / 'setup_templates/demo_scope.json', pathlib.Path.home() / 'ImSwitchConfig/imcontrol_setups')"
```

Then start ImSwitch2 (`imswitch`) and choose the setup: on the very first start the setup chooser
opens by itself, afterwards use **Hardware > Pick hardware setup...** (ImSwitch2 restarts). The
page `docs/devices/micromanager.rst` lists what you should see in each panel.

## Convert a Micro-Manager configuration

```
python -m imswitch_device_micromanager convert /full/path/MMConfig_scope.cfg -o scope_setup.json
python -m imswitch.imcontrol.model.plugins validate-setup scope_setup.json
```

writes the setup skeleton and a `scope_setup.conversion-report.txt` that lists every device it did
not write and every value you still have to fill in (a light's `wavelength`, the axis name of a
stage that is not the focus device). Nothing is loaded or initialised, and nothing is invented. In
the config editor the same conversion is **Import Micro-Manager...** (Hardware > Edit hardware
configuration...), which also gives bridge devices a label drop-down filled from the hub's `.cfg`.

## Tests

The tests run against the real MMCore with the demo adapters; there is no hardware and no hand-written
fake core. `tests/test_e2e_app.py` goes all the way: it boots ImControl headlessly on the demo template
(only the napari canvas is replaced; it cannot get an OpenGL context offscreen), so it needs the same
environment as ImSwitch2's own UI tests, with `QT_QPA_PLATFORM=offscreen` on a machine without a display.
From the ImSwitch2 repository root:

```
pip install -e ".[test]"
pip install -e "examples/plugins/imswitch-device-micromanager[test]"
python -m pytest -p no:napari examples/plugins/imswitch-device-micromanager/tests
```

The tests do not share an MMCore between processes, so do not run them with `pytest-xdist`;
`test_e2e_app.py` shares one app between tests that run in file order and skips itself under
`pytest-xdist` and `pytest-randomly`. The discovery tests are skipped until the plugin is installed
into the environment. CI runs the suite in its own job on Python 3.11.

`tools/p0_probe.py` is the measurement script behind the numbers in the design record (frame rate,
drain latency, overflow behaviour, signal backend); it is not part of the package.

## Rig checklist (nothing here has touched a microscope yet)

This plugin is **red-zone equivalent**: it can move stages, open shutters and switch light sources. Everything
is verified on the Micro-Manager demo adapters only. On a rig, safest step first; stop at the first surprise and
send the log. Red zone: the pull request's red-zone box names
`imswitch/imcontrol/model/managers/detectors/DetectorManager.py` (the frame queue budget has a public name,
`queueBudgetBytes`; no behaviour change), which the reviewer reads too. With `allowStartupMotion: true` the lab
is responsible for everything the `.cfg` does, at every load and every reconnect.

0. **Before the first connect.** `grep` the lab's `.cfg` for `Startup`, `Initialize` and every `Property` line
   after it. `initializeAllDevices` (`Property,Core,Initialize,1`) may home or switch on, per adapter: find out
   for each adapter before the first connect, with the objective retracted and the lasers interlocked. List
   the devices the `.cfg` loads that **no light manager maps** (lasers, LED drivers, shutters, DA lines): the
   bridge never switches them off; check them by eye or with a power meter. `grep` the `.cfg` for a label
   declared by two `Device` lines and for lines of 4100 bytes or more (the hub refuses both). Check every
   unmapped device **and every light the bridge refused** with a power meter: the demo `DShutter` starts open
   about half of the time. Pre-init properties that act at initialization (start-up power, auto-start, homing on
   init) are not checked. For a State-kind light confirm which `Label` position is closed. Look at camera
   trigger and auxiliary outputs at startup: with `allowStartupMotion` they can drive light sources.
1. **Demo configuration, no hardware.** Install with `mm-test-adapters`, boot `demo_scope.json`, record a few
   frames. The recording's `<detector>/metadata/Detector` group has the `Camera:MM ...` provenance keys.
2. **Your `.cfg` with the Startup preset refused.** Point a hub at the lab's `.cfg` with `allowStartupMotion`
   *not* set, hardware powered but nothing in the light path that can be hurt (objective retracted, lasers
   interlocked). Every `System`/`Startup` or post-init `Property` line except on `Core`, image processors and
   a camera's Exposure/Binning/PixelType/Gain/Offset/ReadoutMode/ReadoutTime/BitDepth must make the hub report ERROR and name the lines (Generic devices, which many laser
   and controller adapters are, included); nothing may move. Take those lines out of the `.cfg` (or decide to
   set `allowStartupMotion: true`, with the objective clear) and reconnect: the same check runs again.
3. **Lights.** With the lasers' interlock or beam block in place, start with a light open or on: after the
   start it must be off and Hardware status must show *emission off (verified)*. "Verified" is what the
   adapter reports: confirm it with a **power meter**. Power is not zeroed, and for a TTL or analog keyed laser
   the Micro-Manager enable may not be the real gate: find the real gate. Switch it on and off from the Laser
   panel and watch the physical shutter or power meter. Repeat after **Reconnect**.
   For a light that uses the Utilities **Property**, **State Device** or **Multi** shutter, "verified off" is
   only what the shutter itself reports: check at the **target device** with a power meter, and confirm that
   its `State Device` / `Target Device` (and `Target Property`) are set. Power-meter every light that was
   refused for an **enable** error, and watch the log for read-back errors from a busy shutter at adoption.
   A power write that changes the light's on/off state puts the light in ERROR (it is switched off first):
   power-meter that light too. On **Windows** check that `TEMP` is an ASCII folder and what happens with a
   non-ASCII user profile (the checked `.cfg` copy needs an ASCII folder, else the load is refused).
4. **A stage inside a tiny range.** Give each stage a `posRangeUm` of a few micrometres around where it is,
   objective retracted from the sample. A move inside must work; a move outside, and `nan` or `inf` from a
   script, must be refused with a message while the stage stays (read the position on its own controller).
   Widen the range only after that. `posRangeUm` is in MMCore's coordinates: recheck it after every power-up
   and after every Reference.
5. **Reference.** Only for a stage with `homeable: true`, only with the stage clear and the sample removed:
   the Reference action homes to the adapter's own origin and is **unbounded** by `posRangeUm`. Use it for XY
   only unless the Z home direction is known.
6. **Recording.** Record with the real camera, then check the library path and sha256 in the file against the
   adapter you installed (the hash was taken when MMCore loaded the library), and the `.cfg` sha256 against
   `sha256sum` of the file.

## Rig comparison

For a camera that both an ImSwitch2 manager and a Micro-Manager adapter can drive (a Hamamatsu through
`HamamatsuManager` and `HamamatsuHam`), `src/imswitch_device_micromanager/setup_templates/hamamatsu_native_vs_bridge.json`
carries both entries with one of them under `disabledDevices` (the camera's driver allows one open handle, so the
two runs are sequential), and `tools/compare_cameras.py` measures a detector headlessly (`measure SETUP --detector
NAME --out report.json`) and diffs two reports (`diff A.json B.json`). The template needs hardware, so it is
shipped with the package but **not** listed in `imswitch.json` and not offered by the config editor.
`headless.py` (`boot`, `record_frames`, `read_recording`) is the harness the end-to-end tests and the tool share.

## License

GPL-3.0-or-later, like the other bundled plugins. MMCore is LGPL-2.1 (through the `pymmcore` wheel); the
Micro-Manager device adapters have their own licenses, some wrapping proprietary vendor SDKs.
