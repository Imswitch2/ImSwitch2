"""Saving a part of the running setup (a laser preset, a ROI, the focus-camera
ROI, shortcuts) writes that part into the setup file as it is on disk, and a
save that fails leaves the file as it was."""

import json
from unittest.mock import patch

import numpy as np
import pytest

from imswitch.imcontrol.model import configfiletools
from imswitch.imcontrol.model.Options import Options
from imswitch.imcontrol.view.guitools.ViewSetupInfo import ViewSetupInfo


SETUP = {
    "lasers": {
        "488": {"managerName": "MockLaserManager", "valueRangeMin": 0,
                "valueRangeMax": 100, "wavelength": 488,
                "comment": "max 20 mW on this rig"},
    },
    "scan": {
        "scanWidgetType": "Expert", "scanDesigner": None, "scanDesignerParams": {},
        "TTLCycleDesigner": None, "TTLCycleDesignerParams": {}, "sampleRate": 100000,
        "defaultScan": "overview.json",
    },
    "focusLock": {"camera": "FocusCam", "positioner": "Z", "updateFreq": 10,
                  "frameCropx": 0, "frameCropy": 0, "frameCropw": 100,
                  "frameCroph": 100, "siteNote": "kept"},
    "topLevelNote": "kept",
    "availableWidgets": ["Laser", "Scan"],
}


def _setupFile(tmp_path, data=SETUP):
    path = tmp_path / "rig.json"
    path.write_text(json.dumps(data, indent=4), encoding="utf-8")
    return path, Options(setupFileName="rig.json", setupFolder=str(tmp_path))


def test_a_save_that_cannot_be_written_leaves_the_setup_file_as_it_was(tmp_path):
    path, options = _setupFile(tmp_path)
    before = path.read_text(encoding="utf-8")
    setupInfo = configfiletools.loadSetupInfo(options, ViewSetupInfo)
    setupInfo.setLaserPreset("imaging", {"488": {"value": object()}})

    with pytest.raises(TypeError):
        configfiletools.saveSetupInfo(options, setupInfo)
    assert path.read_text(encoding="utf-8") == before
    with pytest.raises(TypeError):
        configfiletools.saveSetupInfo(options, setupInfo, sections=["laserPresets"])
    assert path.read_text(encoding="utf-8") == before
    assert [p.name for p in tmp_path.iterdir()] == ["rig.json"]


def test_a_numpy_laser_value_is_saved_as_a_plain_number(tmp_path):
    path, options = _setupFile(tmp_path)
    setupInfo = configfiletools.loadSetupInfo(options, ViewSetupInfo)
    setupInfo.setLaserPreset("imaging", {"488": {"value": np.int64(20)}})
    setupInfo.setLaserPreset("bright", {"488": {"value": np.float32(30.5)}})

    configfiletools.saveSetupInfo(options, setupInfo, sections=["laserPresets"])

    reloaded = configfiletools.loadSetupInfo(options, ViewSetupInfo)
    assert json.loads(path.read_text(encoding="utf-8"))["laserPresets"] == {
        "imaging": {"488": {"value": 20}}, "bright": {"488": {"value": 30.5}},
    }
    assert set(reloaded.laserPresets) == {"imaging", "bright"}


def test_a_preset_save_keeps_what_the_config_studio_saved_meanwhile(tmp_path):
    path, options = _setupFile(tmp_path)
    running = configfiletools.loadSetupInfo(options, ViewSetupInfo)

    # The Config Studio saves the running setup: a lower limit, a new laser.
    edited = json.loads(path.read_text(encoding="utf-8"))
    edited["lasers"]["488"]["valueRangeMax"] = 20
    edited["lasers"]["640"] = {"managerName": "MockLaserManager", "valueRangeMin": 0,
                               "valueRangeMax": 50, "wavelength": 640}
    path.write_text(json.dumps(edited, indent=2, ensure_ascii=False), encoding="utf-8")

    running.setLaserPreset("imaging", {"488": {"value": 10}})
    configfiletools.saveSetupInfo(options, running, sections=["laserPresets"])

    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["lasers"] == edited["lasers"]
    assert after["laserPresets"] == {"imaging": {"488": {"value": 10}}}
    assert path.read_text(encoding="utf-8").startswith('{\n  "lasers"')  # its indent


def test_a_section_save_keeps_keys_the_typed_setup_does_not_know(tmp_path):
    path, options = _setupFile(tmp_path)
    setupInfo = configfiletools.loadSetupInfo(options, ViewSetupInfo)
    setupInfo.setROI("centre", 10, 20, 300, 400)

    configfiletools.saveSetupInfo(options, setupInfo, sections=["rois"])

    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["lasers"]["488"]["comment"] == "max 20 mW on this rig"
    assert after["scan"]["defaultScan"] == "overview.json"
    assert after["topLevelNote"] == "kept"
    assert after["rois"] == {"centre": {"x": 10, "y": 20, "w": 300, "h": 400}}


def test_a_part_of_a_section_is_saved_without_the_rest_of_it(tmp_path):
    path, options = _setupFile(tmp_path)
    setupInfo = configfiletools.loadSetupInfo(options, ViewSetupInfo)
    setupInfo.focusLock = setupInfo.focusLock.__class__(
        **{**setupInfo.focusLock.__dict__, "frameCropx": 5, "updateFreq": 99})

    configfiletools.saveSetupInfo(
        options, setupInfo, sections=[("focusLock", "frameCropx")])

    focusLock = json.loads(path.read_text(encoding="utf-8"))["focusLock"]
    assert focusLock["frameCropx"] == 5
    assert focusLock["updateFreq"] == 10  # not this save's part
    assert focusLock["siteNote"] == "kept"


def test_deleting_the_last_preset_removes_it_from_the_file(tmp_path):
    path, options = _setupFile(tmp_path, {**SETUP, "laserPresets": {"old": {"488": {"value": 1}}}})
    setupInfo = configfiletools.loadSetupInfo(options, ViewSetupInfo)
    setupInfo.removeLaserPreset("old")

    configfiletools.saveSetupInfo(options, setupInfo, sections=["laserPresets"])

    assert "laserPresets" not in json.loads(path.read_text(encoding="utf-8"))


def test_saving_a_laser_preset_writes_only_the_presets(tmp_path):
    from imswitch.imcontrol._test.unit.test_laser_power_contexts import _controller

    path, options = _setupFile(tmp_path)
    setupInfo = configfiletools.loadSetupInfo(options, ViewSetupInfo)
    ctrl = _controller(setup=setupInfo)  # also changes deviceCategorySettings in memory
    edited = json.loads(path.read_text(encoding="utf-8"))
    edited["lasers"]["488"]["valueRangeMax"] = 20
    path.write_text(json.dumps(edited, indent=4), encoding="utf-8")

    with patch.object(configfiletools, "loadOptions", return_value=(options, False)):
        ctrl.saveLaserPreset("imaging", "live")

    after = json.loads(path.read_text(encoding="utf-8"))
    assert set(after["laserPresets"]) == {"imaging"}
    assert after["lasers"]["488"]["valueRangeMax"] == 20
    assert "deviceCategorySettings" not in after
