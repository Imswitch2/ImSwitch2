"""The lab's metadata template: fields filled in under Session notes, required ones refuse an empty file."""

import json

import numpy as np
import pytest

from imswitch.imcommon.model.SharedAttributes import SharedAttributes
from imswitch.imcontrol.model import metadata_template as mt
from imswitch.imcontrol.model.managers.RecordingManager import RecMode, RecordingManager, SaveFormat, SaveMode
from imswitch.imcontrol._test.unit.test_storage_profiles_recording import (  # noqa: F401 - fixture
    _no_user_profile_file,
    _record,
    _read,
    FakeDetector,
    FakeDetectorsManager,
    _frames,
)

TEMPLATE = {"fields": [
    {"key": "sample", "label": "Sample", "required": True},
    {"key": "user", "label": "Operator", "required": True},
    {"key": "condition", "label": "Condition", "choices": ["control", "treated"]},
]}


def _template(tmp_path, data=TEMPLATE):
    path = tmp_path / "metadata_template.json"
    path.write_text(json.dumps(data))
    return mt.load_template(str(path))


def test_a_template_lists_its_fields_and_says_what_is_missing(tmp_path):
    template = _template(tmp_path)
    assert [f.key for f in template.fields] == ["sample", "user", "condition"] and template.problems == ()
    attrs = SharedAttributes()
    attrs[("notes", "sample")] = "HeLa 3"
    assert mt.missing_required(template, dict(attrs)) == ["Operator"]
    assert "Fill in Operator" in mt.refusal(template, dict(attrs))
    attrs[("notes", "user")] = "lr"
    assert mt.refusal(template, dict(attrs)) == ""


def test_bad_entries_are_reported_and_left_out_and_no_file_is_no_template(tmp_path):
    template = _template(tmp_path, {"fields": [{"key": "session"}, {"key": "1bad"}, {"key": "ok"}, {"key": "ok"}]})
    assert [f.key for f in template.fields] == ["ok"] and len(template.problems) == 3
    assert mt.load_template(str(tmp_path / "none.json")).fields == ()
    broken = tmp_path / "broken.json"
    broken.write_text("{")
    assert "cannot be read" in mt.load_template(str(broken)).problems[0]


def _manager_with(template, attrs):
    cam = FakeDetector("CAM", shape=(6, 8))
    rm = RecordingManager(FakeDetectorsManager([cam]))
    rm.addStartCheck(lambda: mt.refusal(template, dict(attrs)))
    return rm, cam


def test_a_required_field_left_empty_refuses_recordings_and_snaps_before_a_file_exists(qtbot, tmp_path):
    template = _template(tmp_path)
    attrs = SharedAttributes()
    rm, cam = _manager_with(template, attrs)
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(RuntimeError, match="Fill in Sample, Operator"):
        rm.startRecording(detectorNames=["CAM"], recMode=RecMode.UntilStop, savename=str(out / "rec"),
                          saveMode=SaveMode.Disk, saveFormat=SaveFormat.HDF5, attrs={"CAM": {}})
    with pytest.raises(RuntimeError, match="Fill in"):
        rm.snapImagePrev("CAM", str(out / "s"), SaveFormat.TIFF, _frames(1)[0], {"CAM": {}})
    assert list(out.iterdir()) == []
    attrs[("notes", "sample")], attrs[("notes", "user")] = "HeLa 3", "lr"
    _record(qtbot, out, rm, cam, SaveFormat.HDF5, _frames(3))
    assert [p.name for p in out.iterdir()] == ["rec_CAM.hdf5"]


def test_the_dialog_shows_the_fields_marks_the_required_and_publishes_edits(qtbot, tmp_path):
    from imswitch.imcontrol.view.SessionNotesDialog import SessionNotesDialog

    dialog = SessionNotesDialog()
    qtbot.addWidget(dialog)
    dialog.setTemplate(_template(tmp_path))
    assert dialog.fieldsBox.isVisibleTo(dialog)
    assert "Sample, Operator" in dialog.statusLabel.text()
    changed = []
    dialog.sigFieldChanged.connect(lambda key, value: changed.append((key, value)))
    dialog._fieldInputs["sample"].setText("HeLa 3")
    dialog._fieldInputs["condition"].setCurrentText("treated")
    assert changed == [("sample", "HeLa 3"), ("condition", "treated")]
    dialog.setFieldValues({"user": "lr", "sample": "HeLa 3"})          # seeding announces nothing
    assert len(changed) == 2 and dialog.statusLabel.text() == "Attached to new recordings."


def test_scripts_set_and_read_fields_through_the_api():
    from imswitch.imcontrol.controller.CommunicationChannel import CommunicationChannel

    channel = CommunicationChannel.__new__(CommunicationChannel)
    channel._CommunicationChannel__sharedAttrs = SharedAttributes()
    channel.setSessionField("sample", "HeLa 3")
    assert channel.getSessionField("sample") == "HeLa 3" and channel.getSessionField("user") == ""
