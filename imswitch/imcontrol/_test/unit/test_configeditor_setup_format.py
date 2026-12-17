"""Config Studio and setup format 2.

An older file opens converted, says so, and is written in the new format only
after asking, with the original kept beside it. ``simulate`` is a choice whose
empty entry names the manager's own default, and is offered only where the
manager reads it.
"""

import json

import pytest
from qtpy.QtWidgets import QMessageBox

from imswitch.imcontrol.model import setup_migration as sm
from imswitch.imcontrol.model.configeditor import io
from imswitch.imcontrol.view.configeditor import editor

OLD = {
    "detectors": {
        "Camera": {
            "managerName": "AVManager",
            "managerProperties": {"cameraListIndex": "mock", "avcam": {"exposure": 100}},
            "forAcquisition": True,
        },
    },
    "positioners": {
        "XY": {
            "managerName": "MHXYStageManager",
            "managerProperties": {"rs232device": "", "useMockOnFailure": True},
            "axes": ["X", "Y"], "forPositioning": True,
        },
    },
    "disabledDevices": {
        "rotators": {
            "HWP": {"managerName": "StandaRotatorManager",
                    "managerProperties": {"motorListIndex": 0}},
        },
    },
}


# --- the model helper --------------------------------------------------------

def test_an_old_file_is_upgraded_with_the_format_first():
    upgraded, changes, from_format = io.upgrade_for_editing(OLD)
    assert from_format == 1
    assert list(upgraded)[0] == sm.FORMAT_KEY and upgraded[sm.FORMAT_KEY] == sm.CURRENT_SETUP_FORMAT
    camera = upgraded["detectors"]["Camera"]
    assert camera["simulate"] == "always"
    assert camera["managerProperties"] == {"cameraSettings": {"exposure": 100}}
    assert upgraded["positioners"]["XY"]["simulate"] == "onFailure"
    assert changes
    assert "avcam" in json.dumps(OLD)                 # the input is not touched


def test_a_disabled_device_is_upgraded_too():
    upgraded, changes, _ = io.upgrade_for_editing(OLD)
    assert upgraded["disabledDevices"]["rotators"]["HWP"]["managerProperties"] == {"index": 0}
    assert any(change.path[0] == "disabledDevices" for change in changes)


def test_a_current_file_comes_back_unchanged():
    current, _, _ = io.upgrade_for_editing(OLD)
    again, changes, from_format = io.upgrade_for_editing(current)
    assert (again, changes, from_format) == (current, [], sm.CURRENT_SETUP_FORMAT)


def test_the_backup_name_says_the_format(tmp_path):
    assert io.format_backup_path(str(tmp_path / "rig.json"), 1).name == "rig.v1.json"


# --- the window ----------------------------------------------------------------

@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    setup_dir = tmp_path / "imcontrol_setups"
    setup_dir.mkdir()
    monkeypatch.setattr(editor.MainWindow, "_OPTIONS_SEARCH_ROOTS", [tmp_path])
    monkeypatch.setattr(editor, "_default_setup_dir", lambda: setup_dir)
    monkeypatch.setattr(editor, "_user_template_dir", lambda: tmp_path / "templates")
    win = editor.MainWindow(start_folder=str(setup_dir))
    win.setup_dir = setup_dir
    yield win
    win._modified = False
    win._compare_modified = False
    win.close()


@pytest.fixture
def old_file(window):
    path = window.setup_dir / "rig.json"
    path.write_text(json.dumps(OLD, indent=4), encoding="utf-8")
    return path


def _answer(monkeypatch, yes):
    asked = []

    def confirm(*args):
        asked.append(args)
        return yes
    monkeypatch.setattr(editor, "_confirm_format_upgrade_save", confirm)
    return asked


def test_an_old_file_opens_converted_and_says_so(window, old_file):
    original = old_file.read_bytes()
    window._load_file(str(old_file))
    assert window._data[sm.FORMAT_KEY] == sm.CURRENT_SETUP_FORMAT
    assert window._data["detectors"]["Camera"]["simulate"] == "always"
    assert not window._upgrade_banner.isHidden()
    assert "rig.v1.json" in window._upgrade_lbl.text()
    assert old_file.read_bytes() == original           # nothing written by opening
    assert not window._modified


def test_saving_asks_then_keeps_the_original(window, old_file, monkeypatch):
    original = old_file.read_bytes()
    asked = _answer(monkeypatch, True)
    window._load_file(str(old_file))
    window._save_file()
    assert len(asked) == 1
    backup = old_file.with_name("rig.v1.json")
    assert backup.read_bytes() == original
    saved = json.loads(old_file.read_text(encoding="utf-8"))
    assert saved[sm.FORMAT_KEY] == sm.CURRENT_SETUP_FORMAT
    assert saved["detectors"]["Camera"]["managerProperties"] == {"cameraSettings": {"exposure": 100}}
    assert window._upgrade_banner.isHidden()
    window._save_file()                                 # now a format 2 file: no question
    assert len(asked) == 1


def test_cancel_writes_nothing(window, old_file, monkeypatch):
    original = old_file.read_bytes()
    _answer(monkeypatch, False)
    window._load_file(str(old_file))
    window._save_file()
    assert old_file.read_bytes() == original
    assert not old_file.with_name("rig.v1.json").exists()
    assert not window._upgrade_banner.isHidden()


def test_an_existing_backup_is_never_overwritten(window, old_file, monkeypatch):
    original = old_file.read_bytes()
    backup = old_file.with_name("rig.v1.json")
    backup.write_text("first backup", encoding="utf-8")
    _answer(monkeypatch, True)
    window._load_file(str(old_file))
    window._save_file()
    assert backup.read_text(encoding="utf-8") == "first backup"
    assert old_file.with_name("rig.v1-2.json").read_bytes() == original


def test_a_backup_is_not_offered_as_a_setup(tmp_path):
    from imswitch.imcontrol.model import setupfolder
    for name in ("rig.json", "rig.v1.json", "rig.v1-2.json", "v1.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    assert setupfolder.listSetupFiles(tmp_path) == ["rig.json", "v1.json"]
    assert io.is_format_backup("rig.v1-2.json") and not io.is_format_backup("rig.json")


def test_the_reference_pane_is_upgraded_and_its_save_asks_too(window, old_file, monkeypatch):
    original = old_file.read_bytes()
    asked = _answer(monkeypatch, True)
    window._compare_upgrade = window._upgrade_for_pane(str(old_file), json.loads(original))
    assert window._compare_upgrade["data"]["detectors"]["Camera"]["simulate"] == "always"
    window._compare_data = window._compare_upgrade.pop("data")
    window._compare_path = str(old_file)
    assert window._save_compare_file()
    assert len(asked) == 1
    assert old_file.with_name("rig.v1.json").read_bytes() == original


def test_save_as_elsewhere_leaves_the_original_and_asks_nothing(window, old_file, monkeypatch):
    original = old_file.read_bytes()
    asked = _answer(monkeypatch, True)
    window._load_file(str(old_file))
    other = old_file.with_name("rig_new.json")
    window._write_file(str(other))
    assert asked == []
    assert old_file.read_bytes() == original
    assert json.loads(other.read_text(encoding="utf-8"))[sm.FORMAT_KEY] == sm.CURRENT_SETUP_FORMAT


def test_a_new_file_starts_in_the_current_format(window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    window._modified = False
    window._new_file()
    assert window._data[sm.FORMAT_KEY] == sm.CURRENT_SETUP_FORMAT
    assert window._upgrade_banner.isHidden()


# --- the simulate choice ---------------------------------------------------------

def _simulate_field(manager_name):
    schema = editor._schema_for_manager(manager_name)
    return next((f for f in schema.get("top", []) if f.get("key") == "simulate"), None)


@pytest.mark.parametrize("manager_name", ["AVManager", "MHXYStageManager", "AAAOTFLaserManager"])
def test_simulate_is_a_choice_naming_the_managers_default(manager_name):
    field = _simulate_field(manager_name)
    assert field is not None and field["type"] == "select"
    assert field["opts"] == [None, *sm.SIMULATE_VALUES]
    default = sm.ruleFor(manager_name).defaultSimulate
    assert field["option_labels"] == {"None": f"default ({default})"}


def test_simulate_is_on_the_basic_tab():
    assert _simulate_field("MHXYStageManager")["grp"] == "Basic"


def test_rs232_devices_offer_simulate_with_their_on_failure_default():
    field = _simulate_field("RS232Manager")
    assert field is not None and field["option_labels"] == {"None": "default (onFailure)"}


@pytest.mark.parametrize("manager_name", ["NidaqLaserManager", "BSC203StageManager"])
def test_simulate_is_not_offered_where_the_manager_does_not_read_it(manager_name):
    assert _simulate_field(manager_name) is None


# --- the Connection tab ------------------------------------------------------------

@pytest.mark.parametrize("manager_name, keys", [
    ("HamamatsuManager", {"index", "serial", "cameraModel"}),
    ("TISManager", {"index"}),
    ("Cobolt0601NewLaserManager", {"ports"}),
    ("MHXYStageManager", {"rs232device"}),
])
def test_how_a_device_is_reached_is_on_the_connection_tab(manager_name, keys):
    schema = editor._schema_for_manager(manager_name)
    grouped = {f["key"]: f["grp"] for f in schema.get("props", [])}
    assert keys <= set(grouped)
    assert {grouped[k] for k in keys} == {"Connection"}
    assert all(g != "Connection" for k, g in grouped.items() if k not in editor.CONNECTION_KEYS)
