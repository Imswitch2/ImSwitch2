"""An object property with declared members is edited member by member, and a
free-form JSON field never saves text that is not JSON.

The case: ``{exposure: 25000}`` typed into the ``defaults`` box of a TIS camera
was saved as the *string* ``"{exposure: 25000}"`` and the detector died at start.
"""
import copy
import json
from pathlib import Path

import pytest
from qtpy.QtTest import QTest

from imswitch.imcontrol.view.configeditor import editor
from imswitch.imcontrol.view.configeditor.section_form import FieldWidget

TIS_SCHEMA = json.loads(
    (Path(__file__).resolve().parents[4] / "examples/plugins/imswitch-device-tis/src"
     / "imswitch_device_tis/schemas/tis_camera_ic4.schema.json").read_text(encoding="utf-8")
)
MANAGER = "tis.camera-ic4"


@pytest.fixture
def pe(qapp, monkeypatch):
    real = editor._plugin_schema_for_manager
    monkeypatch.setattr(
        editor, "_plugin_schema_for_manager",
        lambda name: TIS_SCHEMA if name == MANAGER else real(name),
    )
    return editor.PropertyEditor()


def _apply(pe_, device):
    received = []
    pe_.sig_apply.connect(lambda _c, _n, d: received.append(d))
    pe_.load_device("detectors", "Cam", copy.deepcopy(device))
    return received


def _device(**props):
    return {"managerName": MANAGER, "managerProperties": props}


def _type(fw, text):
    fw._w.clear()
    QTest.keyClicks(fw._w, text)


def test_members_are_fields_of_their_own(pe):
    _apply(pe, _device(cameraSerial="X", defaults={"exposure_us": 100}))
    sub = {k for (s, k) in pe._field_widgets if s == "nested:defaults"}
    assert sub == {"exposure_us", "gain", "trigger_mode", "trigger_source", "trigger_activation"}
    assert ("props", "defaults") not in pe._field_widgets
    assert pe._field_defs[("nested:defaults", "trigger_mode")]["type"] == "select"
    assert pe._field_defs[("nested:defaults", "exposure_us")]["type"] in ("int", "float")
    assert "Defaults" in [pe._tabs.tabText(i) for i in range(pe._tabs.count())]


def test_untouched_round_trip_changes_nothing(pe):
    device = _device(cameraSerial="X", defaults={"exposure_us": 100, "trigger_mode": "Hardware",
                                                 "trigger_source": None, "vendor_extra": [1, 2]})
    received = _apply(pe, device)
    pe._do_apply()
    assert received[0] == device


def test_edit_writes_the_nested_object_and_keeps_undeclared_keys(pe):
    device = _device(defaults={"exposure_us": 100, "vendor_extra": {"a": 1}})
    received = _apply(pe, device)
    _type(pe._field_widgets[("nested:defaults", "exposure_us")], "25000")
    pe._field_widgets[("nested:defaults", "exposure_us")]._touched = True
    pe._do_apply()
    assert received[0]["managerProperties"]["defaults"] == {"exposure_us": 25000, "vendor_extra": {"a": 1}}


def test_unset_members_write_nothing_and_a_new_object_is_the_file_format(pe):
    received = _apply(pe, _device(cameraSerial="X"))
    pe._do_apply()
    assert "defaults" not in received[0]["managerProperties"]
    fw = pe._field_widgets[("nested:defaults", "trigger_mode")]
    fw._w.setCurrentIndex(fw._w.findText("Hardware"))
    fw._touched = True
    pe._do_apply()
    assert received[1]["managerProperties"]["defaults"] == {"trigger_mode": "Hardware"}


def test_null_member_round_trips(pe):
    received = _apply(pe, _device(defaults={"trigger_activation": None}))
    pe._do_apply()
    assert received[0]["managerProperties"]["defaults"] == {"trigger_activation": None}


def test_other_keys_field_edits_undeclared_keys_and_can_remove_them(pe):
    received = _apply(pe, _device(defaults={"exposure_us": 5, "old": 1, "keep": 2}))
    extra = pe._field_widgets[("nested_extra:defaults", "__other__")]
    assert json.loads(extra._w.text()) == {"old": 1, "keep": 2}
    _type(extra, '{"keep": 2, "new": 3}')
    pe._do_apply()
    assert received[0]["managerProperties"]["defaults"] == {"exposure_us": 5, "keep": 2, "new": 3}


def test_invalid_json_in_other_keys_is_refused_and_nothing_is_written(pe):
    received = _apply(pe, _device(defaults={"exposure_us": 5}))
    extra = pe._field_widgets[("nested_extra:defaults", "__other__")]
    _type(extra, "{exposure: 25000}")
    pe._do_apply()
    assert received == []
    assert "double quotes" in pe._val_lbl.text() and '{"key": value}' in pe._val_lbl.text()
    assert "border" in extra._w.styleSheet()
    _type(extra, '"just text"')
    pe._do_apply()
    assert received == [] and "must be an object" in pe._val_lbl.text()


def test_free_form_field_refuses_text_that_is_not_json(qapp):
    fw = FieldWidget({"key": "k", "label": "K", "type": "json", "req": False, "expects": "object"}, {})
    assert fw.validation_error() == ""
    _type(fw, "{exposure: 25000}")
    fw._touched = True
    assert "not valid JSON" in fw.validation_error()
    _type(fw, '{"exposure_us": 25000}')
    assert fw.validation_error() == "" and fw._w.styleSheet() == ""
    _type(fw, "")
    assert fw.validation_error() == ""


def test_untyped_json_field_may_hold_a_string(qapp):
    fw = FieldWidget({"key": "k", "label": "K", "type": "json", "req": False}, "abc")
    _type(fw, '"abc"')
    fw._touched = True
    assert fw.validation_error() == "" and fw.get_value() == "abc"
    _type(fw, "abc")
    assert "not valid JSON" in fw.validation_error()


def test_array_typed_field_refuses_an_object(qapp):
    fw = FieldWidget({"key": "k", "label": "K", "type": "json", "req": False, "expects": "array"}, [])
    _type(fw, '{"a": 1}')
    fw._touched = True
    assert "must be an array" in fw.validation_error()


def test_section_dialog_does_not_accept_invalid_json(qapp):
    from imswitch.imcontrol.view.configeditor.section_form import SectionEditorDialog
    schema = {"key": "s", "title": "S", "section": True, "fields": [
        {"key": "blob", "label": "Blob", "type": "json", "default": "{}", "req": False, "grp": "Basic", "tip": "", "opts": []}]}
    dlg = SectionEditorDialog("s", schema, {"blob": {"a": 1}}, {})
    fw = dlg._field_widgets[("field", "blob")]
    _type(fw, "{a: 1}")
    fw._touched = True
    dlg._try_apply()
    assert dlg.result() == 0
    assert "double quotes" in dlg._err_lbl.text()
    _type(fw, '{"a": 2}')
    dlg._try_apply()
    assert dlg.result_data == {"blob": {"a": 2}}
