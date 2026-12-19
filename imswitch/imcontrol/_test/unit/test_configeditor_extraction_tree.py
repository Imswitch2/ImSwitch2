"""Extraction over the real manager tree: the Phase 0 exit criterion.

The rule tests pin what the extractor may conclude from a snippet. These pin
what it concludes from ImSwitch itself -- the numbers the plan quotes, the
managers it names, and a checked-in snapshot that fails the moment a manager
reads a new key without the schemas being regenerated (Phase 1 turns that
into the drift guard; here it already tells you *which* manager moved).
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from imswitch.imcontrol.model.configeditor import extraction as ex
from imswitch.imcontrol.model.configeditor.catalog import build_catalog
from imswitch.imcontrol.model.plugins.registry import build_default_registry

_REPO = Path(__file__).resolve().parents[4]
MANAGERS_ROOT = _REPO / "imswitch" / "imcontrol" / "model" / "managers"
SETUPS_DIR = _REPO / "imswitch" / "_data" / "user_defaults" / "imcontrol_setups"
DOCS_DIR = _REPO / "docs" / "devices"
SNAPSHOT = Path(__file__).with_name("configeditor_extraction_snapshot.json")
TOOL = _REPO / "tools" / "extract_manager_schemas.py"


def core_catalog():
    """The core catalog: built-in registry, discovery off, explicit root.

    What the tool uses, so the figures do not depend on plugins installed on
    the machine running the tests. Every manager maps to its exact
    ``python_name``: the registry's, or where ``MultiManager`` imports an
    unregistered one from.
    """
    registry = build_default_registry(discover=False)
    python_names = {c.id: c.python_name for c in registry.list_contributions()}
    catalog = build_catalog(registry=registry, managers_root=MANAGERS_ROOT)
    return {
        info.manager_name: python_names.get(info.manager_name)
        or ex.legacy_python_name(info.manager_name, info.category)
        for info in catalog.managers()
    }


@pytest.fixture(scope="module")
def extractions():
    catalog = core_catalog()
    return ex.extract_managers(
        sorted(catalog), managers_root=MANAGERS_ROOT, setups_dir=SETUPS_DIR, docs_dir=DOCS_DIR,
        python_names=catalog,
    )


@pytest.fixture(scope="module")
def report(extractions):
    return ex.coverage_report(extractions, docs=ex.docs_cards(DOCS_DIR))


# ── the numbers the plan quotes ───────────────────────────────────────────
def test_the_coverage_the_plan_is_built_on(report):
    # 65 until the four camera managers whose drivers were never in the tree (Basler, ESP32Cam, GXPIPY, JetsonCam) were removed by the magic-number audit.
    # 64: the NI-DAQ and simulated step scan engines (kind scan_engine).
    # 65: the pulse-generator scan engine. 66: the step-protocol engine. 68:
    # the step-board positioner and laser managers (set by hand, §7.8).
    # 72 with main's instruments (2026-10-28): two mock and two Thorlabs.
    assert report.managers == 72, ("61 plus RS232Manager, the four scan engines, two "
                                   "step-board devices, two mock and two Thorlabs instruments")
    # 58 after the first review: helper call sites (LaserManager.getProperty,
    # ThorlabsMFF._read_info), module and method functions handed the dict
    # (DetectorManager.configuredCameraPixelSize), and Info parameters of
    # methods other than __init__ are all followed now.
    # ... plus RS232Manager itself, once the catalog stopped skipping it.
    # Four fewer since the removed camera managers (see above): 59 -> 55.
    # 57: the simulated step engine reads its board's properties. 58: the
    # pulse-generator engine its generator and channels. 59: the
    # step-protocol engine its port. 61: the step-board positioner and laser.
    # 63: the Teensy and the Pulse Streamer, built from pulseGenerators entries.
    # 67 with main's instruments: the four instrument managers read
    # self._managerProperties, which their base binds from the InstrumentInfo,
    # so all four list their keys.
    # 66 since setup format 2: the device-level simulate setting replaced
    # useMockOnFailure, the only property StandaRotatorManager-like managers read.
    # 64 with the revision of setup format 2: the flip mirrors read their
    # serial, invert, initialState and stateNames as device-level fields, and
    # TriggerScopeLaserManager no longer reads minVolt/maxVolt (only the
    # TriggerScope manager uses them, as its DAC range).
    assert report.reads_any == 64
    assert report.with_keys == 64
    # Nine of the spellings are APD/PMT snake_case aliases of camelCase
    # properties and fold into one property each.
    # 218 before the merge with the acquisition-layout branch: the removed
    # camera managers took 12 keys, the PMT's aiVoltageMin/aiVoltageMax and
    # the Thorlabs camera's frameBufferDepth added 3. 210: AAAOTF's
    # useMockOnFailure. 213: LeicaDMIZPositionerManager's shared-hardware
    # calibCsvPath boundary read. 215 after open-loop positioner reference
    # defaults added defaultReferenceVoltage to NI-DAQ and TriggerScope;
    # 216: the APD's mockSample. 221: the simulated step engine's timingGridS,
    # analogChannels, digitalLines, triggerLatencyS and maxSteps. 223: the
    # pulse-generator engine's pulseGenerator and channels. 227: the
    # step-protocol engine's port, baudrate, replyTimeoutS and simulatedBoard.
    # 229: the simulated step engine's triggerMinPulseS and clockAccuracyPpm
    # (to lead or follow another engine, M6). 233: the step-board
    # positioner's conversionFactor, minVolt and maxVolt, and its laser's
    # calibCsvPath. 242: a pulseGenerators entry's keys -- the Teensy's seven
    # (the teensyPulse section's), the Pulse Streamer's ipAddress -- and the
    # pulse-generator laser's pulseGenerator. 248 with Lifetime 2.0:
    # SwabianTimeTaggerManager's click_role / start_role / line_role (the
    # roles it reads on the setup's shared timeTagger block), its
    # background_rate_hz, frame_role and live_fit_period_s.
    # 276 with main (2026-10-28), +28: the instrument managers' 18 keys (mocks
    # 7, PM100 4, PAX1000 7), MockPAX plate1Rotator / plate2Rotator,
    # useMockOnFailure on Kinesis stage / rotator, Standa, ThorCam TSI,
    # Photometrics, Allied Vision and PiCam (reconnect 2.0 R-3), and the
    # Hamamatsu's mockSample (the APD's was here already). 269: the Swabian
    # detector's seven card properties (click/start/line_channel, *_trigger,
    # trigger_levels) are retired -- the timeTagger block describes the card.
    # 282 with the device-failure policy (fix/startup-device-failures), +13:
    # the useMockOnFailure opt-ins of the rs232 stages and of the lasers and
    # stages that are now absent rather than silently mocked on failure.
    # 283 with feat/timetagger-usability: the Swabian detector's measurement
    # (flim / counting); its photon_input takes over click_role's key,
    # click_role becoming photon_input's older spelling (alias 10).
    # 285 with feat/virtual-sample: the PMT's mockSample and the Hamamatsu's
    # mockRandomSeed.
    # 287 with feat/replay-settings: calibrationId on the NI-DAQ and AA AOTF
    # lasers (the calibration store). 289: the Marzhauser stage's velocity
    # and acceleration.
    # Hamamatsu's mockSample (the APD's was here already).
    # MoNaLISA reconstruction defaults belong to processing, not detector
    # hardware schemas (main's PR #69 adds none here).
    # 289 with main's device-failure policy (#96): its 13 new properties,
    # useMockOnFailure on the Marzhauser, Piezoconcept (two) and SQUID stages,
    # the legacy Cobolt 06-01, the managers sharing its base and the further
    # devices that PR moved from an automatic mock to an opt-in one.
    # On dev, with main's Hamamatsu camera identity (#107): cameraModel and cameraSerialNumber.
    # 293 with the virtual microscope: the AVManager's mockSample and
    # mockRandomSeed (a mock camera images it).
    # 262 with setup format 2: one device-level simulate replaced the per-manager
    # useMockOnFailure, simulation, simulation_mode and mockermode reads, and
    # the mock-only camera index of the AV, PiCam and Photometrics cameras.
    # 254 with the revision of setup format 2: the four flip mirror keys are
    # device-level fields, TriggerScopeLaserManager's minVolt/maxVolt are gone,
    # and RS232's rtscts/dsrdtr/xonxoff/bytesize were dropped.
    # 255: the AVManager's mockSensorSizePx (the widefield demo's 1024 x 1024 chip).
    assert report.keys == 255  # 254 before; 261 before; 262 before KinesisStageManager's deprecated unitsPerUm spelling was dropped (setup format 2)
    assert report.alias_spellings == 1  # only the Swabian click_role -> photon_input; 10 before the APD/PMT snake_case aliases and unitsPerUm were dropped
    # 70 before the removed camera managers took their 8 required keys.
    # 63: the step-board positioner's conversionFactor. 65 with main's
    # device-reconnection rebase: CoolLED and MPB read rs232device unguarded
    # at construction now (their status descriptors reuse that name instead
    # of re-reading it), so it is required, as it is for every other
    # RS232-backed laser. 62 with Lifetime 2.0: SwabianTimeTagger's three
    # channels are read only without a timeTagger block, so the schema no
    # longer requires them. 64 with main's instruments: PM100/PAX serial.
    # 58 with setup format 2: an address is not needed by a simulated device,
    # so the AV, Photometrics and TIS camera index, the PiCam host and the
    # KDC101 port are read only when the hardware is opened.
    # 53 with the revision of setup format 2: KDC101's velocity/acceleration
    # conversion factors are optional (only the velocity setters use them),
    # TriggerScopeLaserManager no longer reads minVolt/maxVolt, and
    # RS232Manager's receiveTermination has a driver default.
    assert report.required == 53, ("60 under the guard-aware rule, RS232Manager's port and "
                                   "receiveTermination, the step-board positioner's "
                                   "conversionFactor, CoolLED/MPB rs232device, PM100/PAX "
                                   "serial, minus the three Swabian channels, minus five addresses a simulation does not need")
    # +7 simulated step, +2 pulse-generator, +4 step-protocol engine properties,
    # +3 step-board positioner and laser properties, +9 pulse generators' and
    # the pulse-generator laser's; -2 CoolLED/MPB rs232device, now required;
    # +9 Lifetime 2.0: the three Swabian role properties, background_rate_hz,
    # frame_role, live_fit_period_s, and the three channels, now optional;
    # 212 with main: the instrument managers' optional keys, the seven
    # useMockOnFailure flags and the Hamamatsu's mockSample. 205: the seven
    # retired Swabian card properties. 218: the device-failure policy's 13
    # useMockOnFailure flags (all optional; required unchanged).
    # 219: the Swabian detector's optional measurement.
    # 221: the PMT's mockSample and the Hamamatsu's mockRandomSeed.
    # 223: the two calibrationId. 225: Marzhauser velocity/acceleration.
    # useMockOnFailure flags and the Hamamatsu's mockSample.
    # 225 with main's #96: its 13 new properties, all optional.
    # 230: the AVManager's mockSample and mockRandomSeed.
    # 201 with the revision of format 2: -6 flip mirror keys (device-level
    # fields now), +1 Hamamatsu mockSensorSizePx, +2 KDC101 conversion
    # factors and +1 RS232 receiveTermination now optional.
    # 202: the AVManager's mockSensorSizePx.
    assert report.optional == 202  # 201 before; 203 before; 204 before the deprecated KinesisStage unitsPerUm key was dropped; 228 before setup format 2 removed the per-manager simulation switches
    assert report.refs == 14
    # +2 defaultReferenceVoltage, +1 mockSample, +4 simulated step engine
    # properties read with .get(): no default is guessed for a board. 37:
    # the pulse-generator engine's channels (absent: every channel). 40: the
    # step-protocol engine's port, baudrate and replyTimeoutS (required as
    # the port says, checked by the engine). 42: the simulated step engine's
    # triggerMinPulseS and clockAccuracyPpm (absent: undeclared, unknown).
    # 44: the step-board positioner's minVolt and maxVolt (absent: no clamp).
    # 48: the Teensy's port, the Pulse Streamer's ipAddress, and the
    # pulseGenerator a laser or engine names (absent: the teensyPulse one).
    # 50: MHXYStage and PiezoconceptZ read rs232device with .get() (None
    # default) for their status descriptors instead of inside try/except.
    # 53: the three Swabian legacy channels are read with a None default.
    # 58 with main: PM100 and PAX1000 read wavelengthNm with .get() (None =
    # keep the instrument's own), MockPAX plate1Rotator / plate2Rotator, and
    # the Hamamatsu's mockSample block (None = no synthetic sample). 55: the
    # three Swabian legacy channels are retired.
    # 57 with feat/virtual-sample: the PMT's mockSample and the Hamamatsu's
    # mockRandomSeed.
    # 62 with feat/replay-settings: the two calibrationId, the NI-DAQ and AA
    # AOTF lasers' calibCsvPath now read with .get(), and the step-board
    # laser's calibCsvPath, read with .get() since it resolves through the
    # shared calibration table on dev.
    # 64: Marzhauser velocity/acceleration (absent = controller untouched).
    # 66: the AVManager's mockSample and mockRandomSeed.
    # 62 with the revision of setup format 2: the flip mirrors' nullable
    # keys became device-level fields; Hamamatsu's mockSensorSizePx and
    # KDC101's two conversion factors (now optional) joined.
    assert report.none_default_only == 62
    # 117/118 until Phase 5: PiezoconceptZManager2's card is read as its own
    # (range_um belongs to it), and the docs drift test made every card list
    # every property its manager reads -- 17 rows added, all agreeing.
    # 135 before the removed camera managers' cards went with them (129), plus
    # the PMT's aiVoltageMax, which shared a row with aiVoltageMin and so was
    # never counted as documented. 131: AAAOTF's useMockOnFailure. 134:
    # Cobolt scanResumeSettleMs, PI runtime_timeout_ms, and Leica stand
    # availableCubes are now documented by their cards.
    # 135: NidaqPositionerManager.defaultReferenceVoltage is now documented
    # too; 136: and the APD's mockSample. 141: the simulated step engine's
    # five properties (docs/devices/scan_engines.rst). 143: the
    # pulse-generator engine's two. 147: the step-protocol engine's four.
    # 149: the simulated step engine's two clock and trigger properties.
    # 153: the step-board positioner's three and laser's one. 162: the
    # Teensy's seven, the Pulse Streamer's one (docs/devices/
    # pulse_generators.rst) and the pulse-generator laser's pulseGenerator.
    # 168 with Lifetime 2.0: the Swabian role properties, background_rate_hz,
    # frame_role and live_fit_period_s have their own rows. 196 with main:
    # docs/devices/instruments.rst's 18 instrument keys, MockPAX's plate
    # rotators, the seven useMockOnFailure rows and the Hamamatsu's mockSample.
    # 189: the seven retired Swabian card-property rows are gone. 201 with the
    # device-failure policy: its 12 useMockOnFailure rows in docs/devices.
    # 202: the Swabian detector's measurement row (photon_input has
    # click_role's row, click_role being its older spelling).
    # 204: the PMT's mockSample row and the Hamamatsu's mockRandomSeed.
    # 206: the two calibrationId rows. 208: Marzhauser velocity/acceleration.
    # 208 with main's #96: the device cards' rows for 12 of its properties.
    # 212: the AVManager's mockSample and mockRandomSeed rows.
    # 184 with setup format 2: the per-manager simulation switches left the cards.
    # 184 with its revision: the Hamamatsu mockSensorSizePx row.
    # 185: the AVManager's mockSensorSizePx card row.
    assert (report.docs_agree, report.docs_documented) == (185, 185)


def test_kinds_come_from_code_then_examples_then_docs(report):
    # 92: the PMT's aiVoltageMin/aiVoltageMax are read with a numeric default.
    # 93: AAAOTF's useMockOnFailure is read with a bool default.
    # 96 after the MoNaLISA2 manager updates: scanResumeSettleMs,
    # Leica availableCubes, and PI runtime_timeout_ms add code-derived types.
    # 97: the simulated step engine's timingGridS is read as a float. 98:
    # the step-board positioner's conversionFactor. 100 with main's
    # device-reconnection rebase: Elliptec's address (int()) and port (str())
    # are coerced in code. 103 with Lifetime 2.0's typed Swabian reads. 126
    # with main: the 16 instrument keys read through float()/int()/str() and
    # the seven useMockOnFailure reads through bool(). 122: the retired
    # Swabian card properties' float() and mapping reads. 135 with the
    # device-failure policy: its 13 useMockOnFailure reads through bool().
    # 136: the Swabian detector's measurement, read through str().
    # the seven useMockOnFailure reads through bool().
    # 139 with main's #96: its 13 new properties are read through bool().
    # 113 with the revision of setup format 2: the flip mirror reads moved to
    # device-level fields and TriggerScopeLaserManager dropped minVolt/maxVolt.
    # 114: the AVManager's mockSensorSizePx, read with a list default.
    assert report.typed_by_code == 114  # 113 before; 139 before simulate replaced the per-manager switches
    assert report.typed_with_examples > report.typed_by_code
    assert report.typed_with_docs > report.typed_with_examples
    assert report.typed_with_docs <= report.keys


def test_no_selectable_manager_reads_another_devices_properties(report):
    """The strict receiver rule discards only TriggerScopeManager, which is not selectable."""
    assert report.discarded == []


def test_the_tree_has_no_uncertain_requiredness_today(report):
    """Not a rule -- a fact about the tree, so a future one is noticed."""
    assert report.uncertain_keys == []


def test_the_tree_has_no_unresolved_reads_today(report):
    """SwabianTimeTagger used to index trigger_levels by a channel number
    computed at runtime in __init__, the three reads the extractor reported
    as unresolved rather than guessed. The card's channels now live on the
    setup's timeTagger block and the detector's card properties are retired
    (read only, by iteration, to print the block to add), so nothing is
    reported. Not a rule -- a fact about the tree, so a future one is
    noticed."""
    assert report.unresolved == []


def test_no_writes_masquerade_as_reads(report):
    assert report.writes == 0


# ── the managers the exit criterion names ─────────────────────────────────
def test_aaaotf_guarded_reads_are_optional_and_nothing_is_constrained(extractions):
    props = extractions["AAAOTFLaserManager"].properties
    assert {"calibCsvPath", "channel", "frequencyMHz", "protocolProfile",
            "rs232device", "toggleTrueExternal", "ttlToggling"} <= set(props)
    for key in ("calibCsvPath", "ttlToggling", "toggleTrueExternal"):
        assert props[key].required == ex.OPTIONAL, key
    # Base-class reads come first: LaserManager.hasProperty("calibCsvPath") is
    # an inherited membership check; the manager's own read is a .get() (it
    # was a subscript inside try/except KeyError before the shared
    # calibration loader).
    assert any(read.guard == "in" for read in props["calibCsvPath"].reads)
    assert any(read.guard == "get" for read in props["calibCsvPath"].reads)
    assert props["calibrationId"].required == ex.OPTIONAL
    assert any(read.guard == "in" for read in props["ttlToggling"].reads)
    assert {k for k, p in props.items() if p.required == ex.REQUIRED} == {"channel", "rs232device"}
    assert props["rs232device"].ref_category == "rs232devices"
    # The code never wraps a read in Path()/int()/.items(): nothing is provable.
    assert all(p.constraint is None for p in props.values())
    assert props["ttlToggling"].kind == ex.KIND_BOOLEAN
    assert props["ttlToggling"].kind_source == ["docs:boolean"]
    assert props["protocolProfile"].nullable


def test_thorcam_camera_serial_is_nullable_and_typed_by_the_examples(extractions):
    spec = extractions["ThorCamTSIManager"].properties["serial"]
    assert spec.nullable is True
    assert spec.kind == ex.KIND_STRING
    assert spec.kind_source == ["example:string"]
    assert spec.constraint is None


def test_apd_has_no_snake_case_aliases_any_more(extractions):
    props = extractions["APDManager"].properties
    assert "mock_random_seed" not in props
    assert props["mockRandomSeed"].aliases == ()
    assert props["mockPhotonCountMean"].aliases == ()
    assert props["mockPhotonCountMean"].kind == ex.KIND_NUMBER


def test_the_swabian_click_role_alias_folds_into_photon_input(extractions):
    props = extractions["SwabianTimeTaggerManager"].properties
    assert "click_role" not in props
    assert props["photon_input"].aliases == ("click_role",)


def test_cobolt_inherits_its_reads_from_the_lantz_base(extractions):
    manager = extractions["Cobolt0601LaserManager"]
    assert manager.classes[0] == "Cobolt0601LaserManager"
    assert "LantzLaserManager" in manager.classes
    assert "ports" in manager.properties


def test_detectors_inherit_camera_pixel_size_through_a_module_function(extractions):
    """DetectorManager reads CAMERA_PIXEL_SIZE_KEY inside configuredCameraPixelSize(managerProperties)."""
    for name in ("HamamatsuManager", "ThorCamTSIManager", "APDManager"):
        spec = extractions[name].properties["cameraPixelSizeUm"]
        assert spec.nullable and spec.required == ex.OPTIONAL
        assert spec.reads[0].via == "function:configuredCameraPixelSize"


def test_thorlabs_mff_reads_no_manager_properties(extractions):
    # Setup format 2 moved serial, invert, initialState and stateNames to
    # device-level fields of FlipMirrorInfo; the manager reads no
    # managerProperties any more.
    manager = extractions.get("ThorlabsMFFManager")
    assert manager is None or not manager.properties


def test_thorcam_camera_settings_carry_their_sub_keys(extractions):
    spec = extractions["ThorCamTSIManager"].properties["cameraSettings"]
    assert spec.constraint == {"type": "object"}
    assert {"exposureUs", "gain", "operationMode"} <= set(spec.sub_properties)


def test_pistage_usb_description_is_optional(extractions):
    # Read directly at construction since the reconnect rework (it is kept
    # for re-resolving the USB device on reconnect), with .get(): optional.
    spec = extractions["PIStageManager"].properties["usbDescription"]
    assert spec.required == "optional"
    assert spec.reads[0].via == "literal"


def test_rs232_manager_is_open_because_the_driver_takes_the_whole_dict():
    # Extracted from the tree directly: the catalog's legacy scan skips
    # ``RS232Manager`` as a base class, although shipped setups select it by
    # that name and a template exists for it. Noted in the plan as a catalog
    # gap; not this module's to fix.
    tree = ex.extract_tree_indexed(MANAGERS_ROOT)
    class_id = ex.resolve_class_name("RS232Manager", tree, ex.legacy_python_name("RS232Manager", "rs232devices"))
    assert class_id == "imswitch.imcontrol.model.managers.rs232.RS232Manager:RS232Manager"
    manager = ex.merge_manager("RS232Manager", tree.classes, class_name=class_id)
    assert manager.open_passthrough is True
    assert {"port", "receiveTermination"} <= set(manager.properties)


def test_hamamatsu_vendor_dict_is_an_object_with_no_sub_keys(extractions):
    props = extractions["HamamatsuManager"].properties
    assert props["cameraSettings"].constraint == {"type": "object"}
    assert not any(key.startswith("cameraSettings.") for key in props)


def test_camera_list_index_is_optional_in_code(extractions):
    """The optional blank default is a string; the override keeps the union widget."""
    spec = extractions["HamamatsuManager"].properties["index"]
    assert spec.required == ex.OPTIONAL
    assert spec.kind == ex.KIND_STRING
    assert spec.constraint is None


# ── the snapshot ──────────────────────────────────────────────────────────
def test_extraction_matches_the_checked_in_snapshot(report):
    """Regenerate with tools/extract_manager_schemas.py --report --json."""
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    actual = report.snapshot()
    assert actual["totals"] == expected["totals"], (
        "coverage changed; if a manager legitimately gained or lost a property, "
        "regenerate: python tools/extract_manager_schemas.py --report --json "
        f"> {SNAPSHOT.relative_to(_REPO)}"
    )
    moved = [
        (a["name"], e, a)
        for a, e in zip(actual["managers"], expected["managers"])
        if a != e
    ]
    assert not moved, f"per-manager coverage moved: {moved[:5]}"


# ── the tool never imports the manager stack ──────────────────────────────
def test_the_tool_runs_with_manager_and_qt_imports_forbidden(tmp_path):
    """A fresh process where importing any manager module or Qt raises.

    ``imswitch/imcontrol/model/__init__.py`` imports both; the tool installs a
    bare package object in its place. If that ever regresses, this fails on
    the first forbidden import rather than passing by accident.
    """
    import os
    import subprocess
    import sys

    guard = tmp_path / "forbid_imports.py"
    guard.write_text(textwrap.dedent('''
        import importlib.abc, sys
        FORBIDDEN = ("imswitch.imcontrol.model.managers", "qtpy", "PyQt5", "PyQt6", "PySide2", "PySide6")
        class Forbid(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if any(name == f or name.startswith(f + ".") for f in FORBIDDEN):
                    raise ImportError(f"forbidden import in the extraction tool: {name}")
                return None
        sys.meta_path.insert(0, Forbid())
        sys.argv = ["extract_manager_schemas.py", "--report", "--json"]
        import runpy
        runpy.run_path(sys.argv_tool, run_name="__main__")
    ''').replace("sys.argv_tool", repr(str(TOOL))), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(_REPO), "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run([sys.executable, str(guard)], capture_output=True, text=True, env=env, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    assert "imswitch.imcontrol.model.managers" not in result.stderr
    totals = json.loads(result.stdout)["totals"]
    assert totals["managers"] == 72

