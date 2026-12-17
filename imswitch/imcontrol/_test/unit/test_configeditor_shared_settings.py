"""Config Studio: use one device setting in every local setup with that device.

A COM port or serial number belongs to the physical device: when it changes,
the other setups on the computer that drive the device should change too.
Right-click a field, *Use this value in other setups…*, pick the files.
"""

import json

import pytest
from qtpy.QtCore import Qt
from qtpy.QtTest import QTest
from qtpy.QtWidgets import QComboBox, QDialog

from imswitch.imcontrol.model.configeditor import shared_settings as ss
from imswitch.imcontrol.model.configeditor import textpatch

PORT = ss.SettingPath("props", "port")

CURRENT = {
    "setupFormat": 2,
    "positioners": {"Stage": {"managerName": "KDC101PositionerManager",
                              "managerProperties": {"port": "COM5", "serial": "27000001"},
                              "axes": ["X"]}},
}

# Written by hand, format 1: its layout must survive.
OTHER_TEXT = """{
    "positioners": {
        "Stage": {
            "managerName": "KDC101PositionerManager",
            "managerProperties": {"port": "COM3", "serial": "27000001"},
            "axes": ["X"]
        },
        "Focus": {"managerName": "KDC101PositionerManager", "managerProperties": {"port": "COM3"}, "axes": ["Z"]},
        "Renamed": {"managerName": "KDC101PositionerManager", "managerProperties": {"port": "COM8", "serial": "27000001"}},
        "Unrelated": {"managerName": "KDC101PositionerManager", "managerProperties": {"port": "COM9"}},
        "Piezo": {"managerName": "JenaPiezoZManager", "managerProperties": {"port": "COM3"}}
    }
}
"""


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "current.json").write_text(json.dumps(CURRENT, indent=2), encoding="utf-8")
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "other.json").write_text(OTHER_TEXT, encoding="utf-8")
    return tmp_path


def _find(folder, **kwargs):
    device = CURRENT["positioners"]["Stage"]
    return ss.find_candidates(folder, "positioners", "Stage", device, PORT, "COM5",
                              old_value="COM3", exclude=folder / "current.json", **kwargs)


# --- finding the same device -------------------------------------------------

def test_the_same_device_is_found_by_name_identity_or_old_value(folder):
    found = {c.device: c for c in _find(folder)}
    assert set(found) == {"Stage", "Renamed", "Focus"}       # not Unrelated, not the other manager
    assert found["Stage"].match == ss.MATCH_NAME and found["Stage"].suggested
    assert found["Renamed"].match == ss.MATCH_IDENTITY and found["Renamed"].suggested
    assert found["Focus"].match == ss.MATCH_OLD_VALUE and not found["Focus"].suggested
    assert found["Stage"].current == "COM3"
    assert all(c.relative == "lab/other.json" for c in found.values())


def test_the_open_file_is_not_offered(folder):
    assert all(c.relative != "current.json" for c in _find(folder))


def test_a_device_that_already_has_the_value_is_not_suggested(folder):
    text = OTHER_TEXT.replace('"port": "COM3", "serial"', '"port": "COM5", "serial"')
    (folder / "lab" / "other.json").write_text(text, encoding="utf-8")
    stage = next(c for c in _find(folder) if c.device == "Stage")
    assert stage.already_set and not stage.suggested


def test_a_disabled_device_and_an_old_manager_spelling_are_found(folder):
    data = json.loads(OTHER_TEXT)
    data["disabledDevices"] = {"positioners": {"Stage": data["positioners"].pop("Stage")}}
    (folder / "lab" / "other.json").write_text(json.dumps(data), encoding="utf-8")
    stage = next(c for c in _find(folder) if c.device == "Stage")
    assert stage.enabled is False and stage.suggested


def test_a_newer_format_file_is_listed_but_not_written(folder):
    data = json.loads(OTHER_TEXT)
    data["setupFormat"] = 99
    (folder / "lab" / "other.json").write_text(json.dumps(data), encoding="utf-8")
    stage = next(c for c in _find(folder) if c.device == "Stage")
    assert "newer" in stage.problem and not stage.suggested


def test_a_same_name_device_with_another_serial_or_simulated_is_not_ticked(folder):
    text = OTHER_TEXT.replace('"port": "COM3", "serial": "27000001"',
                              '"port": "COM3", "serial": "27999999"')
    (folder / "lab" / "other.json").write_text(text, encoding="utf-8")
    stage = next(c for c in _find(folder) if c.device == "Stage")
    assert "another serial" in stage.conflict and not stage.suggested

    data = json.loads(OTHER_TEXT)
    data["setupFormat"] = 2
    data["positioners"]["Stage"]["simulate"] = "always"
    (folder / "lab" / "other.json").write_text(json.dumps(data), encoding="utf-8")
    stage = next(c for c in _find(folder) if c.device == "Stage")
    assert "simulated" in stage.conflict and not stage.suggested


def test_an_entry_that_would_be_rewritten_in_format_2_is_not_ticked(folder):
    text = OTHER_TEXT.replace('"port": "COM3", "serial": "27000001"',
                              '"port": "COM3", "serial": "27000001", "useMockOnFailure": true')
    (folder / "lab" / "other.json").write_text(text, encoding="utf-8")
    stage = next(c for c in _find(folder) if c.device == "Stage")
    assert stage.upgrades_entry and not stage.suggested


# --- writing -----------------------------------------------------------------

def test_only_the_setting_changes_and_the_layout_is_kept(folder):
    stage = next(c for c in _find(folder) if c.device == "Stage")
    ss.apply_setting(stage, "positioners", PORT, "COM5")
    text = (folder / "lab" / "other.json").read_text(encoding="utf-8")
    assert text == OTHER_TEXT.replace('"port": "COM3", "serial"', '"port": "COM5", "serial"')


def test_an_entry_with_old_names_is_written_as_imswitch_reads_it(folder):
    text = OTHER_TEXT.replace('"port": "COM8", "serial": "27000001"',
                              '"port": "COM8", "serial": "27000001", "useMockOnFailure": true')
    (folder / "lab" / "other.json").write_text(text, encoding="utf-8")
    renamed = next(c for c in _find(folder) if c.device == "Renamed")
    assert renamed.upgrades_entry
    ss.apply_setting(renamed, "positioners", PORT, "COM5")
    entry = json.loads((folder / "lab" / "other.json").read_text())["positioners"]["Renamed"]
    # The format 1 original is kept, as the editor keeps it when it saves.
    assert (folder / "lab" / "other.v1.json").read_text(encoding="utf-8") == text
    assert entry["managerProperties"]["port"] == "COM5"
    assert "useMockOnFailure" not in entry["managerProperties"]
    assert entry["simulate"] == "onFailure"


def test_a_range_written_under_its_old_name_is_replaced_not_shadowed(tmp_path):
    (tmp_path / "old.json").write_text(json.dumps({"positioners": {"XY": {
        "managerName": "BSC203StageManager",
        "managerProperties": {"port": "COM9", "travelRangeUm": 8000}}}}, indent=4))
    device = {"managerName": "BSC203StageManager", "managerProperties": {"rangeUm": [0, 6000]}}
    setting = ss.SettingPath("props", "rangeUm")
    [candidate] = ss.find_candidates(tmp_path, "positioners", "XY", device, setting, [0, 6000])
    assert candidate.current == [0, 8000]                   # compared in format 2
    ss.apply_setting(candidate, "positioners", setting, [0, 6000])
    props = json.loads((tmp_path / "old.json").read_text())["positioners"]["XY"]["managerProperties"]
    assert props == {"port": "COM9", "rangeUm": [0, 6000]}


def test_a_top_level_and_a_nested_setting(tmp_path):
    (tmp_path / "s.json").write_text(json.dumps({"setupFormat": 2, "detectors": {"Cam": {
        "managerName": "AVManager", "managerProperties": {"cameraSettings": {"exposure": 10}},
        "forAcquisition": True}}}))
    device = {"managerName": "AVManager", "managerProperties": {"cameraSettings": {"exposure": 20}},
              "displayFlipX": True}
    for setting, value in ((ss.SettingPath("top", "displayFlipX"), True),
                           (ss.SettingPath("nested:cameraSettings", "exposure"), 20)):
        [candidate] = ss.find_candidates(tmp_path, "detectors", "Cam", device, setting, value)
        ss.apply_setting(candidate, "detectors", setting, value)
    cam = json.loads((tmp_path / "s.json").read_text())["detectors"]["Cam"]
    assert cam["displayFlipX"] is True and cam["managerProperties"]["cameraSettings"] == {"exposure": 20}


def test_a_device_removed_meanwhile_is_an_error_and_nothing_is_written(folder):
    stage = next(c for c in _find(folder) if c.device == "Stage")
    path = folder / "lab" / "other.json"
    data = json.loads(OTHER_TEXT)
    del data["positioners"]["Stage"]
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        ss.apply_setting(stage, "positioners", PORT, "COM5")
    assert path.read_bytes() == before


@pytest.mark.parametrize("new", [
    {"a": 1, "b": {"c": [1, 2], "d": "x"}, "e": None},
    {"a": 1, "b": {"c": [1, 2]}},
    {"a": 2, "b": {"c": [1, 2], "d": "x", "f": True}},
    {"b": {"d": "y"}},
])
def test_textpatch_keeps_what_did_not_change(new):
    text = '{\n  "a": 1,\n  "b": {"c": [1, 2], "d": "x"}\n}\n'
    result = textpatch.rewrite(text, new)
    assert json.loads(result) == new
    if new.get("a") == 1:
        assert result.startswith('{\n  "a": 1,')


# --- Config Studio -------------------------------------------------------------

@pytest.fixture
def window(qapp, folder, monkeypatch):
    from imswitch.imcontrol.view.configeditor import editor
    monkeypatch.setattr(editor.MainWindow, "_OPTIONS_SEARCH_ROOTS", [folder])
    monkeypatch.setattr(editor, "_default_setup_dir", lambda: folder)
    monkeypatch.setattr(editor, "_user_template_dir", lambda: folder / "templates")
    win = editor.MainWindow(start_folder=str(folder))
    win._load_file(str(folder / "current.json"))
    yield win
    win._modified = False
    win._compare_modified = False
    win.close()


def test_the_editor_writes_the_ticked_setups(window, folder, monkeypatch):
    from imswitch.imcontrol.view.configeditor import editor
    shown = {}

    def run(dialog):
        shown["rows"] = [dialog._tree.topLevelItem(i).text(1) for i in range(dialog._tree.topLevelItemCount())]
        shown["button"] = dialog._buttons.button(dialog._buttons.Ok).text()
        return QDialog.Accepted
    monkeypatch.setattr(editor.SpreadSettingDialog, "exec_", run)
    window._canvas.select_device("positioners", "Stage", emit=True)
    window._editor._request_spread("props", "port")
    # Focus shares no name or identity, and the port did not change here.
    assert shown["rows"] == ["Stage", "Renamed"]
    assert shown["button"] == "Write to 2 setup(s)"
    positioners = json.loads((folder / "lab" / "other.json").read_text())["positioners"]
    assert positioners["Stage"]["managerProperties"]["port"] == "COM5"
    assert positioners["Renamed"]["managerProperties"]["port"] == "COM5"
    assert positioners["Focus"]["managerProperties"]["port"] == "COM3"
    assert json.loads((folder / "current.json").read_text()) == CURRENT  # the open file is not saved


def test_an_unapplied_edit_is_applied_first_and_spread(window, folder, monkeypatch):
    """The port moved from COM3 (as saved) to COM7: a device elsewhere still
    on COM3 is listed as having the old value, but not ticked."""
    from imswitch.imcontrol.view.configeditor import editor
    shown = {}

    def run(dialog):
        shown["rows"] = {dialog._tree.topLevelItem(i).text(1): dialog._tree.topLevelItem(i).checkState(0)
                         for i in range(dialog._tree.topLevelItemCount())}
        return QDialog.Accepted
    monkeypatch.setattr(editor.SpreadSettingDialog, "exec_", run)
    saved = json.loads(json.dumps(CURRENT))
    saved["positioners"]["Stage"]["managerProperties"]["port"] = "COM3"
    (folder / "current.json").write_text(json.dumps(saved), encoding="utf-8")
    window._load_file(str(folder / "current.json"))
    window._canvas.select_device("positioners", "Stage", emit=True)
    field = window._editor._field_widgets[("props", "port")]
    line = field._w.lineEdit() if isinstance(field._w, QComboBox) else field._w
    line.selectAll()
    QTest.keyClicks(line, "COM7")
    assert field.is_touched()
    window._editor._request_spread("props", "port")
    assert window._data["positioners"]["Stage"]["managerProperties"]["port"] == "COM7"
    stage = json.loads((folder / "lab" / "other.json").read_text())["positioners"]["Stage"]
    assert stage["managerProperties"]["port"] == "COM7"
    assert shown["rows"]["Focus"] == Qt.Unchecked and shown["rows"]["Stage"] == Qt.Checked


def test_the_field_menu_offers_it(window):
    window._canvas.select_device("positioners", "Stage", emit=True)
    field = window._editor._field_widgets[("props", "port")]
    assert field.contextMenuPolicy() == Qt.CustomContextMenu
