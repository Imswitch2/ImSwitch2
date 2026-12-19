"""The Config Studio keeps what ImControl saved into the open setup.

ImControl patches its sections (laser presets, focus-lock crop, rotator
positions, layout, ...) into the running setup file; the Studio writes its
whole document. A save now takes a section the disk changed and the Studio
did not from the disk, and asks before replacing one both changed."""
import json

import pytest

from imswitch.imcontrol.model.configeditor.disk_merge import merge_disk_changes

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
    assert merge.carried == ["laserPresets", "old"] and merge.conflicts == []


def test_a_section_both_changed_differently_is_a_conflict_the_same_change_is_not():
    opened = {"rotators": {"HWP": {"namedPositions": {}}}}
    disk = {"rotators": {"HWP": {"namedPositions": {"In": 10}}}}
    studio = {"rotators": {"HWP": {"namedPositions": {}, "managerName": "M"}}}
    merge = merge_disk_changes(opened, disk, opened, studio, studio)
    assert merge.conflicts == ["rotators"] and merge.data == studio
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


@pytest.mark.parametrize("answer, expected", [("Cancel", 7), ("Save", 2)])
def test_a_section_both_changed_is_written_only_if_the_user_says_so(tmp_path, monkeypatch,
                                                                    answer, expected):
    session, target = _opened(tmp_path, {"lasers": {"L": {"x": 1}}})
    target.write_text(json.dumps({"lasers": {"L": {"x": 7}}}), encoding="utf-8")
    session._data["lasers"]["L"]["x"] = 2
    asked = []
    monkeypatch.setattr(editor.QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or getattr(editor.QMessageBox, answer))
    session._write_file(str(target))
    assert asked and "lasers" in asked[0]
    assert json.loads(target.read_text(encoding="utf-8"))["lasers"]["L"]["x"] == expected
    assert session._data["lasers"]["L"]["x"] == 2          # the Studio's edit stays open


def test_save_as_elsewhere_and_an_unchanged_file_are_written_as_they_are(tmp_path):
    session, target = _opened(tmp_path, {"lasers": {}})
    target.write_text(json.dumps({"lasers": {}, "rois": {"A": 1}}), encoding="utf-8")
    other = tmp_path / "other.json"
    session._write_file(str(other))
    assert json.loads(other.read_text(encoding="utf-8")) == {"lasers": {}}
