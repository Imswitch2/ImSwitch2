"""The Config Studio keeps what ImControl saved into the open setup.

ImControl patches its sections (laser presets, focus-lock crop, rotator
positions, layout, ...) into the running setup file; the Studio writes its
whole document. A save now takes a section the disk changed and the Studio
did not from the disk, and asks before replacing one both changed."""
import json

import pytest

from imswitch.imcontrol.model.configeditor.disk_merge import label, merge_disk_changes, resolve

pytest.importorskip("PyQt5")

from imswitch.imcontrol.view.configeditor import editor  # noqa: E402

from .test_configeditor_session_record import _Label, _Session  # noqa: E402


def test_a_section_changed_on_disk_only_is_kept_one_changed_in_the_studio_is_written():
    opened = {"lasers": {"L": 1}, "laserPresets": {}, "rois": {"A": 1}, "old": 1}
    disk = {"lasers": {"L": 1}, "laserPresets": {"P": {"L": 5}}, "rois": {"A": 1}}
    studio = {"lasers": {"L": 2}, "laserPresets": {}, "rois": {"A": 1}, "old": 1}
    merge = merge_disk_changes(opened, disk, opened, studio, studio)
    assert merge.data == {"lasers": {"L": 2}, "laserPresets": {"P": {"L": 5}},
                          "rois": {"A": 1}}                  # 'old' removed on disk
    assert merge.carried == [("laserPresets",), ("old",)] and merge.conflicts == []


def test_changes_deep_in_a_section_merge_key_by_key():
    # ImControl saves a rotator's positions; the Studio edits another rotator
    opened = {"rotators": {"HWP": {"namedPositions": {}}, "QWP": {"steps": 1}}}
    disk = {"rotators": {"HWP": {"namedPositions": {"In": 10}}, "QWP": {"steps": 1}}}
    studio = {"rotators": {"HWP": {"namedPositions": {}}, "QWP": {"steps": 2}}}
    merge = merge_disk_changes(opened, disk, opened, studio, studio)
    assert merge.conflicts == [] and merge.carried == [("rotators", "HWP")]
    assert merge.data == {"rotators": {"HWP": {"namedPositions": {"In": 10}},
                                       "QWP": {"steps": 2}}}


def test_the_same_place_changed_both_ways_is_a_conflict_resolved_either_way():
    opened = {"focusLock": {"frameCropX": 0, "gain": 1}}
    disk = {"focusLock": {"frameCropX": 32, "gain": 1}}
    studio = {"focusLock": {"frameCropX": 16, "gain": 2}}
    merge = merge_disk_changes(opened, disk, opened, studio, studio)
    assert merge.conflicts == [("focusLock", "frameCropX")] and label(merge.conflicts[0]) == \
        "focusLock.frameCropX"
    assert resolve(merge, keep_disk=True).data == {"focusLock": {"frameCropX": 32, "gain": 2}}
    mine = resolve(merge_disk_changes(opened, disk, opened, studio, studio), keep_disk=False)
    assert mine.data == studio
    same = merge_disk_changes(opened, disk, opened, disk, disk)
    assert same.conflicts == [] and same.carried == []


def _opened(tmp_path, document):
    target = tmp_path / "scope.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    session = _Session()
    session._data = json.loads(json.dumps(document))
    session._status = _Label()
    session.setWindowTitle = lambda title: None
    session._refresh_canvas = lambda: None
    session._remember_disk_state(str(target))
    return session, target


def test_saving_keeps_what_imcontrol_saved_meanwhile(tmp_path):
    session, target = _opened(tmp_path, {"lasers": {"L": {"x": 1}}, "laserPresets": {}})
    # ImControl saves a preset into the running setup ...
    target.write_text(json.dumps({"lasers": {"L": {"x": 1}},
                                  "laserPresets": {"Imaging": {"L": 3}}}), encoding="utf-8")
    # ... while the Studio edits a laser
    session._data["lasers"]["L"]["x"] = 2
    session._write_file(str(target))
    written = json.loads(target.read_text(encoding="utf-8"))
    assert written == {"lasers": {"L": {"x": 2}}, "laserPresets": {"Imaging": {"L": 3}}}
    assert session._data["laserPresets"] == {"Imaging": {"L": 3}}
    assert "kept what ImSwitch saved meanwhile: laserPresets" in session._status.text
    # the next save compares with what was written
    session._data["lasers"]["L"]["x"] = 3
    session._write_file(str(target))
    assert json.loads(target.read_text(encoding="utf-8"))["lasers"]["L"]["x"] == 3


@pytest.mark.parametrize("answer, expected", [(None, 7), ("mine", 2), ("file", 7)])
def test_a_place_both_changed_is_written_as_the_user_says(tmp_path, answer, expected):
    session, target = _opened(tmp_path, {"lasers": {"L": {"x": 1, "y": 1}}})
    target.write_text(json.dumps({"lasers": {"L": {"x": 7, "y": 1}}}), encoding="utf-8")
    session._data["lasers"]["L"]["x"] = 2
    session._data["lasers"]["L"]["y"] = 5
    asked = []
    session._ask_disk_conflict = lambda path, places: asked.append(places) or answer
    session._write_file(str(target))
    assert asked == [["lasers.L.x"]]
    written = json.loads(target.read_text(encoding="utf-8"))["lasers"]["L"]
    assert written["x"] == expected
    assert written["y"] == (1 if answer is None else 5)    # the Studio's other change
    if answer == "file":
        assert session._data["lasers"]["L"] == {"x": 7, "y": 5}


def test_the_compare_pane_keeps_what_imcontrol_saved_too(tmp_path):
    target = tmp_path / "running.json"
    target.write_text(json.dumps({"lasers": {}, "laserPresets": {}}), encoding="utf-8")
    session = _Session()
    session._data = {}
    session._status = _Label()
    session._compare_path = str(target)
    session._compare_data = {"lasers": {}, "laserPresets": {}}
    session._compare_pane = type("Pane", (), {"set_modified": lambda self, v: None})()
    session._remember_disk_state(str(target), slot="compare")
    target.write_text(json.dumps({"lasers": {}, "laserPresets": {"P": 1}}), encoding="utf-8")
    session._compare_data["lasers"]["L"] = {"x": 1}
    assert session._save_compare_file()
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "lasers": {"L": {"x": 1}}, "laserPresets": {"P": 1}}
    assert session._compare_data["laserPresets"] == {"P": 1}


def test_save_as_elsewhere_and_an_unchanged_file_are_written_as_they_are(tmp_path):
    session, target = _opened(tmp_path, {"lasers": {}})
    target.write_text(json.dumps({"lasers": {}, "rois": {"A": 1}}), encoding="utf-8")
    other = tmp_path / "other.json"
    session._write_file(str(other))
    assert json.loads(other.read_text(encoding="utf-8")) == {"lasers": {}}


def test_a_format_1_file_patched_by_imcontrol_merges_in_the_new_names(tmp_path, monkeypatch):
    """The Studio shows a format 1 file upgraded; ImControl meanwhile patches
    the file on disk, still in the old names. The save compares both disk
    versions upgraded, so the old names do not come back beside the new ones,
    and nothing is taken for a conflict."""
    old_pmt = {"managerName": "PMTManager",
               "managerProperties": {"mock_random_seed": 3, "offset_v": 0.1}}
    target = tmp_path / "scope.json"
    target.write_text(json.dumps({"detectors": {"P": old_pmt}, "laserPresets": {}}),
                      encoding="utf-8")
    session = _Session()
    session._data = json.loads(target.read_text(encoding="utf-8"))
    upgrade = session._upgrade_for_pane(str(target), session._data)
    assert upgrade, "the test needs a file that format 2 renames"
    session._data = upgrade.pop("data")
    session._format_upgrade = upgrade
    session._status = _Label()
    session.setWindowTitle = lambda title: None
    session._refresh_canvas = lambda: None
    session._remember_disk_state(str(target))
    # ImControl saves a preset into the running file, in format 1 ...
    target.write_text(json.dumps({"detectors": {"P": old_pmt},
                                  "laserPresets": {"Imaging": {"L": 3}}}), encoding="utf-8")
    # ... while the Studio edits the PMT in the new names
    session._data["detectors"]["P"]["managerProperties"]["offsetV"] = 0.2
    session._ask_disk_conflict = lambda path, places: pytest.fail(f"asked about {places}")
    monkeypatch.setattr(editor, "_confirm_format_upgrade_save", lambda *args: True)
    session._write_file(str(target))
    written = json.loads(target.read_text(encoding="utf-8"))
    props = written["detectors"]["P"]["managerProperties"]
    assert props == {"mockRandomSeed": 3, "offsetV": 0.2}
    assert written["laserPresets"] == {"Imaging": {"L": 3}}
    assert written["setupFormat"] == 2
    assert "kept what ImSwitch saved meanwhile: laserPresets" in session._status.text
    assert "the original is kept as" in session._status.text


def test_a_cancel_at_a_conflict_leaves_no_format_backup(tmp_path, monkeypatch):
    target = tmp_path / "scope.json"
    old = {"detectors": {"P": {"managerName": "PMTManager",
                               "managerProperties": {"offset_v": 0.1}}}}
    target.write_text(json.dumps(old), encoding="utf-8")
    session = _Session()
    session._data = json.loads(target.read_text(encoding="utf-8"))
    upgrade = session._upgrade_for_pane(str(target), session._data)
    session._data = upgrade.pop("data")
    session._format_upgrade = upgrade
    session._status = _Label()
    session.setWindowTitle = lambda title: None
    session._remember_disk_state(str(target))
    old["detectors"]["P"]["managerProperties"]["offset_v"] = 0.5
    target.write_text(json.dumps(old), encoding="utf-8")
    session._data["detectors"]["P"]["managerProperties"]["offsetV"] = 0.2
    session._ask_disk_conflict = lambda path, places: None
    monkeypatch.setattr(editor, "_confirm_format_upgrade_save", lambda *args: True)
    session._write_file(str(target))
    assert json.loads(target.read_text(encoding="utf-8")) == old
    assert sorted(p.name for p in tmp_path.iterdir()) == ["scope.json"]
