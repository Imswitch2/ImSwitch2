"""Storage profiles in the UI: the Recording panel's Storage combo and
Preferences > Storage profiles…. The rules are pinned Qt-free in
test_storage_profiles*.py; here: what the operator sees and what reaches the
options file and the recorder."""
import json
import os
from types import SimpleNamespace

import pytest
from qtpy import QtWidgets

from imswitch.imcontrol.model import storage_profile_editor as ed
from imswitch.imcontrol.model import storage_profiles as sp

_APP = None


@pytest.fixture(scope="module")
def qapp():
    global _APP
    _APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    return _APP


@pytest.fixture
def userfile(tmp_path):
    return str(tmp_path / "config" / "storage_profiles.json")


# --- Qt-free: choices and editor ------------------------------------------------

def test_choices_list_builtins_and_user_profiles_and_disable_what_the_format_cannot_write(
        userfile, monkeypatch):
    sp.save_user_profiles(userfile, [sp.StorageProfile("Mine", "gzip", level=3)])
    monkeypatch.setattr(sp, "_library_missing", lambda codec, fmt: "")
    names = [c.name for c in ed.profile_choices("HDF5", path=userfile)]
    assert names == [p.name for p in sp.BUILTIN_PROFILES] + ["Mine"]

    tiff = {c.name: c for c in ed.profile_choices("TIFF", path=userfile)}
    assert not tiff["Fast (lz4)"].enabled
    assert "LZ4" in tiff["Fast (lz4)"].tooltip
    assert tiff["Mine"].enabled
    assert tiff["Default"].tooltip == sp.BUILTIN_PROFILES[0].description


def test_a_missing_library_disables_the_profile_with_the_way_out(userfile, monkeypatch):
    monkeypatch.setattr(sp, "_import_optional", lambda module: None)
    hdf5 = {c.name: c for c in ed.profile_choices("HDF5", path=userfile)}
    assert not hdf5["Small (zstd)"].enabled
    assert "pip install hdf5plugin" in hdf5["Small (zstd)"].tooltip
    ram = {c.name: c for c in ed.profile_choices("HDF5", ram=True, path=userfile)}
    assert ram["Small (zstd)"].enabled


def test_a_chosen_profile_that_no_longer_exists_is_listed_disabled(userfile):
    choices = ed.profile_choices("HDF5", current="Gone", path=userfile)
    assert choices[-1].name == "Gone" and not choices[-1].enabled
    assert "no storage profile called 'Gone'" in choices[-1].tooltip


def test_editor_new_duplicate_delete_validate_and_save(userfile):
    editor = ed.ProfileEditor(userfile)
    first = editor.new()
    assert first.name == "New profile" and editor.new().name == "New profile 2"
    copy = editor.duplicate("Small (zstd)")
    assert copy.name == "Small (zstd) copy" and copy.codec == "zstd" and copy.level == 9
    editor.delete("New profile 2")

    form = ed.profile_to_form(copy)
    form.update(name="Mine", codec="gzip", level="4", shuffle="off", chunk_frames="8",
                description="x")
    editor.update(copy.name, form)
    editor.save()
    loaded, problems = sp.load_user_profiles(userfile)
    assert problems == []
    assert {p.name for p in loaded} == {"New profile", "Mine"}
    mine = next(p for p in loaded if p.name == "Mine")
    assert (mine.codec, mine.level, mine.shuffle, mine.chunk_frames) == ("gzip", 4, False, 8)
    assert json.load(open(userfile))["version"] == sp.SCHEMA_VERSION


def test_editor_refuses_what_the_profile_rules_refuse(userfile):
    editor = ed.ProfileEditor(userfile)
    profile = editor.new()
    base = ed.profile_to_form(profile)
    for change, fragment in (
            ({"name": ""}, "name is empty"),
            ({"name": "Default"}, "built-in"),
            ({"level": "x"}, "whole number"),
            ({"codec": "zstd", "level": "99"}, "outside 1..22"),
            ({"chunk_frames": "-3"}, "chunk frames"),
            ({"codec": "none", "shuffle": "on"}, "shuffle needs a codec")):
        found, errors = editor.validate(profile.name, {**base, **change})
        assert found is None and any(fragment in e for e in errors), (change, errors)
    editor.new()
    _, errors = editor.validate(profile.name, {**base, "name": "New profile 2"})
    assert any("already a profile" in e for e in errors)


def test_builtins_cannot_be_edited_or_deleted(userfile):
    editor = ed.ProfileEditor(userfile)
    with pytest.raises(sp.StorageProfileError):
        editor.delete("Default")
    with pytest.raises(sp.StorageProfileError):
        editor.update("Default", ed.profile_to_form(sp.BUILTIN_PROFILES[0]))
    assert editor.is_builtin("fast (LZ4)")


def test_codec_choices_are_those_some_format_can_hold():
    assert set(ed.codec_choices()) == set(sp.CODECS)


# --- the dialog ---------------------------------------------------------------

@pytest.fixture
def dialog(qapp, userfile):
    from imswitch.imcontrol.view.StorageProfilesDialog import StorageProfilesDialog
    widget = StorageProfilesDialog(path=userfile)
    widget.show()
    yield widget
    widget.close()
    widget.deleteLater()


def test_dialog_lists_builtins_greyed_and_read_only(dialog):
    texts = [dialog.profileList.item(i).text() for i in range(dialog.profileList.count())]
    assert all("(built-in)" in t for t in texts) and len(texts) == len(sp.BUILTIN_PROFILES)
    assert not dialog.nameEdit.isEnabled() and not dialog.deleteButton.isEnabled()
    assert dialog.builtinLabel.isVisibleTo(dialog)


def test_dialog_duplicate_edit_validate_and_save_writes_the_file(dialog, userfile):
    saved = []
    dialog.sigProfilesChanged.connect(lambda: saved.append(True))
    dialog.profileList.setCurrentRow(3)           # Small (zstd), built in
    dialog.duplicateButton.click()
    assert dialog.currentName() == "Small (zstd) copy"
    assert dialog.nameEdit.isEnabled() and dialog.deleteButton.isEnabled()
    assert dialog.codecBox.currentText() == "zstd" and dialog.levelEdit.text() == "9"

    dialog.levelEdit.setText("99")                # invalid for zstd
    assert dialog.errorLabel.isVisibleTo(dialog) and "outside 1..22" in dialog.errorLabel.text()
    assert not dialog.saveButton.isEnabled()
    assert not dialog.profileList.isEnabled() and not dialog.newButton.isEnabled()
    dialog.save()
    assert not os.path.exists(userfile) and saved == []

    dialog.levelEdit.setText("5")
    dialog.nameEdit.setText("Mine")
    dialog.chunkEdit.setText("4")
    dialog.shuffleBox.setCurrentText("off")
    assert not dialog.errorLabel.isVisibleTo(dialog) and dialog.saveButton.isEnabled()
    dialog.saveButton.click()
    assert saved == [True]
    [mine], problems = sp.load_user_profiles(userfile)
    assert problems == []
    assert (mine.name, mine.codec, mine.level, mine.shuffle, mine.chunk_frames) == (
        "Mine", "zstd", 5, False, 4)


def test_dialog_new_and_delete_user_profiles_only(dialog, userfile):
    dialog.newButton.click()
    assert dialog.currentName() == "New profile"
    dialog.deleteButton.click()
    assert dialog.currentName() == "Default"
    assert not dialog.deleteButton.isEnabled()
    dialog.deleteButton.click()                   # built-in: nothing happens
    assert dialog.profileList.count() == len(sp.BUILTIN_PROFILES)


def test_dialog_refuses_a_builtin_name(dialog):
    dialog.newButton.click()
    dialog.nameEdit.setText("Default")
    assert "built-in" in dialog.errorLabel.text() and not dialog.saveButton.isEnabled()


def test_dialog_reports_a_write_failure_and_stays_open(dialog, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    dialog._editor.path = str(blocker / "sub" / "storage_profiles.json")
    dialog.newButton.click()
    dialog.save()
    assert "Could not save" in dialog.statusLabel.text() and dialog.isVisible()


# --- the Recording panel --------------------------------------------------------

@pytest.fixture
def widget(qapp):
    from imswitch.imcontrol.view.widgets.RecordingWidget import RecordingWidget
    from imswitch.imcontrol.model.Options import Options
    w = RecordingWidget(options=Options(setupFileName="mock.json"))
    yield w
    w.deleteLater()


def test_the_storage_combo_shows_disabled_entries_with_reasons(widget):
    choices = [ed.ProfileChoice("A", True, "fine"), ed.ProfileChoice("B", False, "no lz4 in TIFF")]
    widget.setStorageProfiles(choices, "B")
    assert widget.getStorageProfile() == "B"          # kept although unavailable
    model = widget.storageProfileList.model()
    assert model.item(0).isEnabled() and not model.item(1).isEnabled()
    assert widget.storageProfileList.itemData(1, 3) == "no lz4 in TIFF"  # ToolTipRole
    assert widget.storageProfileList.toolTip() == "no lz4 in TIFF"


def test_only_the_operators_pick_emits(widget):
    seen = []
    widget.sigStorageProfileChanged.connect(seen.append)
    widget.setStorageProfiles([ed.ProfileChoice("A", True, ""), ed.ProfileChoice("B", True, "")], "A")
    assert seen == []
    widget.storageProfileList.activated.emit(1)
    assert seen == ["B"]


# --- the controller -------------------------------------------------------------

class _Manager:
    storageProfileName = "Default"

    def setStorageProfile(self, name):
        self.storageProfileName = name


def _controller(widget, monkeypatch, userfile, saved):
    import importlib
    module = importlib.import_module(
        'imswitch.imcontrol.controller.controllers.RecordingController')
    from imswitch.imcontrol.model import configfiletools
    from imswitch.imcontrol.model.Options import Options

    monkeypatch.setattr(sp, "default_user_profiles_path", lambda: userfile)
    monkeypatch.setattr(sp, "_library_missing", lambda codec, fmt: "")
    options = Options(setupFileName="x.json")
    monkeypatch.setattr(configfiletools, "loadOptions", lambda: (options, False))
    monkeypatch.setattr(configfiletools, "saveOptions", saved.append)
    controller = SimpleNamespace(
        _widget=widget, _master=SimpleNamespace(recordingManager=_Manager()),
        _storageProfileWarning="",
        _RecordingController__logger=SimpleNamespace(error=lambda *a, **k: None))
    for name in ("refreshStorageProfiles", "storageProfileChosen"):
        setattr(controller, name, getattr(module.RecordingController, name).__get__(controller))
    controller._showRecordingStatus = lambda *a, **k: None
    return controller, module


def test_choosing_a_profile_reaches_options_and_the_recorder(widget, monkeypatch, userfile):
    saved = []
    controller, _ = _controller(widget, monkeypatch, userfile, saved)
    controller.refreshStorageProfiles()
    assert widget.getStorageProfile() == "Default"
    controller.storageProfileChosen("Compatible (gzip)")
    assert controller._master.recordingManager.storageProfileName == "Compatible (gzip)"
    [options] = saved
    assert options.recording.storageProfile == "Compatible (gzip)"
    assert widget.getStorageProfile() == "Compatible (gzip)"


def test_a_format_change_reevaluates_and_keeps_an_unavailable_choice(widget, monkeypatch, userfile):
    saved = []
    controller, module = _controller(widget, monkeypatch, userfile, saved)
    shown = []
    monkeypatch.setattr(module.RecordingController, "_showRecordingStatus",
                        lambda self, text, level="info": shown.append((text, level)))
    controller._master.recordingManager.storageProfileName = "Fast (lz4)"
    widget.setSaveFormatByName("HDF5")
    controller.refreshStorageProfiles()
    assert shown == [] or shown[-1][0] == ""

    widget.setSaveFormatByName("TIFF")
    controller.refreshStorageProfiles()
    assert widget.getStorageProfile() == "Fast (lz4)"               # not switched
    assert controller._master.recordingManager.storageProfileName == "Fast (lz4)"
    assert shown[-1][1] == "warning" and "TIFF" in shown[-1][0]
    model = widget.storageProfileList.model()
    assert not model.item(widget.storageProfileList.findData("Fast (lz4)")).isEnabled()
