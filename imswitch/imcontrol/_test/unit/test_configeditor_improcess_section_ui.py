"""ImProcess as a first-class entry of the config editor.

The ImProcess block used to be one row of the System card, shown only once
the file already had a ``processing`` block and otherwise hidden behind
"Add System Section...". It is now an always-visible section of the centre
canvas with its own explained dialog. These tests drive the real widgets
offscreen; the byte-for-byte guarantee is the same as the generic dialog's:
open, Apply untouched, and the block is what it was.
"""

import copy
import json
import sys
import textwrap

import pytest

pytest.importorskip("PyQt5")

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QDialog, QLabel, QMessageBox, QPushButton

from imswitch.imcontrol.view.configeditor import editor

from imswitch.imcontrol._test.unit.configeditor_testing import SHIPPED_SETUPS, assert_json_identical

PROCESSING = editor.SECTION_SCHEMAS["processing"]


@pytest.fixture(autouse=True)
def _fresh_dropin_session(monkeypatch):
    """Each test is a new editor session: no drop-in scan carried over."""
    monkeypatch.setattr(editor, "_DROPIN_CACHE", {})


def _setups() -> dict:
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(SHIPPED_SETUPS.rglob("*.json"))
    }


SETUPS = _setups()
WITH_BLOCK = {name: s["processing"] for name, s in SETUPS.items() if s.get("processing")}


def _distinct_blocks() -> list:
    """One setup name per distinct shipped block (several setups share the same one)."""
    seen, names = set(), []
    for name in sorted(WITH_BLOCK):
        text = json.dumps(WITH_BLOCK[name])
        if text not in seen:
            seen.add(text)
            names.append(name)
    return names

#: P0's extra-keys block: every kind of value the old dialog lost.
RICH_BLOCK = {
    "reconstructors": ["monalisa", "view-only"],
    "processors": ["resize", "drift-correct", "convert-type"],
    "fileWatcherPanel": True,
    "liveStallTimeoutS": 0,
    "liveViewerUpdateIntervalS": 0.5,
    "napariEndpoints": [{"id": "x", "plugin": "p"}],
    "someFutureKey": 1,
}


def _has_devices(setup: dict) -> bool:
    return any(setup.get(cat) for cat in editor.DEVICE_CATS)


def _texts(widget) -> str:
    return "\n".join(label.text() for label in widget.findChildren(QLabel))


def _buttons(widget) -> list[str]:
    return [b.text() for b in widget.findChildren(QPushButton)]


def _button(widget, text: str) -> QPushButton:
    return next(b for b in widget.findChildren(QPushButton) if b.text() == text)


def _dialog(current, **kw) -> "editor.ImProcessSectionDialog":
    return editor.ImProcessSectionDialog(PROCESSING, current, {}, **kw)


def _apply(current, **kw):
    dlg = _dialog(current, **kw)
    dlg._try_apply()
    return dlg


# ── the canvas section ──────────────────────────────────────────────────────
def test_an_empty_setup_shows_the_section_not_configured(qapp):
    canvas = editor.DeviceCanvas()
    canvas.load({})
    text = _texts(canvas)
    assert "ImProcess" in text
    assert "Not configured" in text
    for field in ("reconstructors", "processors"):
        for plugin_id in editor._field_default(editor._schema_fields(PROCESSING)[field]):
            assert plugin_id in text, "the defaults come from the schema"
    assert _buttons(canvas).count("Configure…") == 1
    assert "Edit…" not in _buttons(canvas) and "Remove" not in _buttons(canvas)


def test_every_shipped_setup_shows_the_section_once_in_its_place(qapp):
    """Configured or not, and leading a processor-only setup but following the devices."""
    assert any(not _has_devices(s) for s in SETUPS.values())
    assert any(_has_devices(s) for s in SETUPS.values())
    for name in sorted(SETUPS):
        canvas = editor.DeviceCanvas()
        canvas.load(copy.deepcopy(SETUPS[name]))
        order = canvas._section_order
        assert order.count("improcess") == 1, name
        assert order[-1 if _has_devices(SETUPS[name]) else 0] == "improcess", name
        buttons = _buttons(canvas)
        if name in WITH_BLOCK:
            assert "(configured)" in _texts(canvas), name
            assert "Edit…" in buttons and "Remove" in buttons, name
            assert "Configure…" not in buttons, name
        else:
            assert "(not configured)" in _texts(canvas), name
            assert "Configure…" in buttons and "Edit…" not in buttons, name
        canvas.deleteLater()


def test_the_card_summarises_the_block(qapp):
    canvas = editor.DeviceCanvas()
    canvas.load({"processing": {
        "reconstructors": ["monalisa"],
        "processors": ["resize", "filter"],
        "graphPanel": True,
        "roiManagerPanel": True,
        "frcPanel": False,
        "liveStallTimeoutS": 0,
        "liveViewerUpdateIntervalS": 0.2,
        "someFutureKey": 1,
    }})
    lines = [line.text() for line in canvas._improcess_lines]
    assert "Reconstructors: MoNaLISA (starts active)" in lines
    assert "Processors: 2" in lines
    assert "Analysis panels: graph, ROI manager" in lines
    assert any(
        line.startswith("Live mode:") and "Live stall timeout (s) = 0" in line
        and "interval" not in line   # the interval sits at its default
        for line in lines
    )
    assert "1 custom key" in lines


# ── Apply untouched ─────────────────────────────────────────────────────────
def test_configure_on_an_empty_document_applies_to_the_seed(qapp):
    seed = editor._new_section_seed(PROCESSING)
    dlg = _apply(seed)
    assert dlg.result() == QDialog.Accepted, dlg._err_lbl.text()
    assert_json_identical(dlg.result_data, seed)


def test_every_shipped_block_applies_untouched_unchanged(qapp):
    assert len(_distinct_blocks()) >= 5
    for name in _distinct_blocks():
        block = WITH_BLOCK[name]
        dlg = _apply(copy.deepcopy(block))
        assert dlg.result() == QDialog.Accepted, f"{name}: {dlg._err_lbl.text()}"
        assert_json_identical(dlg.result_data, block)
        assert list(dlg.result_data) == list(block), name


def test_the_extra_keys_block_applies_untouched_unchanged(qapp):
    dlg = _apply(copy.deepcopy(RICH_BLOCK))
    assert dlg.result() == QDialog.Accepted, dlg._err_lbl.text()
    assert_json_identical(dlg.result_data, RICH_BLOCK)
    assert list(dlg.result_data) == list(RICH_BLOCK)


def test_edit_improcess_section_writes_the_seed_for_an_empty_document(qapp, monkeypatch):
    monkeypatch.setattr(
        editor.ImProcessSectionDialog, "exec_",
        lambda self: (self._try_apply(), self.result())[1],
    )
    data = {}
    assert editor._edit_improcess_section(data) is True
    assert_json_identical(data["processing"], editor._new_section_seed(PROCESSING))


def test_cancel_leaves_the_document_alone(qapp, monkeypatch):
    monkeypatch.setattr(editor.ImProcessSectionDialog, "exec_", lambda self: QDialog.Rejected)
    data = {"processing": {"reconstructors": ["monalisa"]}}
    assert editor._edit_improcess_section(data) is False
    assert data == {"processing": {"reconstructors": ["monalisa"]}}


def test_touching_one_option_changes_only_that_key(qapp):
    block = copy.deepcopy(RICH_BLOCK)
    dlg = _dialog(copy.deepcopy(block))
    dlg._field_widgets["graphPanel"]._w.click()
    dlg._try_apply()
    assert_json_identical(dlg.result_data, {**block, "graphPanel": True})


def test_unknown_keys_are_on_the_custom_page_and_kept(qapp):
    dlg = _dialog(copy.deepcopy(RICH_BLOCK))
    assert set(dlg._custom_widgets) == {"someFutureKey"}
    assert dlg.add_custom_field("another", 2) == ""
    dlg._try_apply()
    assert dlg.result_data["another"] == 2
    assert dlg.result_data["someFutureKey"] == 1


def test_a_required_field_left_empty_is_refused(qapp):
    dlg = _dialog(editor._new_section_seed(PROCESSING))
    box = dlg._field_widgets["reconstructors"]._w
    for option_id in box.checked_ids():
        box.checkbox(option_id).click()
    dlg._try_apply()
    assert dlg.result() != QDialog.Accepted
    assert "Reconstructors" in dlg._err_lbl.text()


# ── napari endpoints ────────────────────────────────────────────────────────
#: The documented dock adapter (docs/improcess-napari-plugins.rst).
VALID_ENDPOINT = {
    "id": "napari-skimage:threshold",
    "label": "napari-skimage: Automated threshold",
    "lane": "dock",
    "plugin": "napari-skimage",
    "widget": "Automated Threshold",
    "kinds": ["image"],
}


def _endpoints_text(dlg, text: str) -> None:
    dlg._endpoints._w.setPlainText(text)


@pytest.mark.parametrize("text, expect", [
    ("[{", "not valid JSON"),
    ('[{"label": "no id here"}]', "no id"),
])
def test_a_bad_endpoint_edit_is_refused_with_a_message(qapp, text, expect):
    dlg = _dialog({"reconstructors": ["view-only"]})
    _endpoints_text(dlg, text)
    dlg._try_apply()
    assert dlg.result() != QDialog.Accepted
    assert expect in dlg._err_lbl.text()
    assert dlg.result_data == {}


def test_a_valid_endpoint_edit_is_written(qapp):
    dlg = _dialog({"reconstructors": ["view-only"]})
    _endpoints_text(dlg, json.dumps([VALID_ENDPOINT]))
    dlg._try_apply()
    assert dlg.result() == QDialog.Accepted, dlg._err_lbl.text()
    assert dlg.result_data["napariEndpoints"] == [VALID_ENDPOINT]
    assert list(dlg.result_data) == ["reconstructors", "napariEndpoints"]


def test_untouched_endpoints_are_not_written_when_the_file_had_none(qapp):
    dlg = _apply({"reconstructors": ["view-only"]})
    assert "napariEndpoints" not in dlg.result_data


# ── drop-in plugins ─────────────────────────────────────────────────────────
PLUGIN_SOURCE = textwrap.dedent('''
    from imswitch.improcess.processors.base import Processor

    class TinyProcessor(Processor):
        name = "Tiny (test)"
        id = "user.tiny-test"
        category = "User"
        kinds = ("image",)
''')


@pytest.fixture
def plugins_dir(tmp_path, monkeypatch):
    folder = tmp_path / "improcess_plugins"
    folder.mkdir()
    (folder / "tiny.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    (folder / "broken.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    yield folder
    for name in ("improcess_user_plugin_tiny", "improcess_user_plugin_broken"):
        sys.modules.pop(name, None)


def _dropin_rows(dlg):
    tree = dlg._dropin_tree
    return [
        [tree.topLevelItem(i).text(c) for c in range(tree.columnCount())]
        for i in range(tree.topLevelItemCount())
    ]


def test_dropins_are_listed_read_only_and_the_registries_are_untouched(qapp, plugins_dir):
    from imswitch.improcess.processors import available_processor_ids
    from imswitch.improcess.reconstructors import available_reconstructor_ids

    processors, reconstructors = available_processor_ids(), available_reconstructor_ids()
    dlg = _dialog({"reconstructors": ["view-only"]}, dropin_directory=str(plugins_dir))

    rows = _dropin_rows(dlg)
    assert [r[:4] for r in rows] == [["user.tiny-test", "processor", "Tiny (test)", "tiny.py"]]
    assert dlg._dropin_tree.editTriggers() == dlg._dropin_tree.NoEditTriggers
    assert str(plugins_dir) in _texts(dlg)
    assert "boom" in _texts(dlg), "a file that failed to load is reported"
    assert "not listed in the setup file" in _texts(dlg)
    # nothing was installed
    assert available_processor_ids() == processors
    assert available_reconstructor_ids() == reconstructors
    assert "user.tiny-test" not in available_processor_ids()
    # and the list is not an input: Apply writes no drop-in id
    dlg._try_apply()
    assert_json_identical(dlg.result_data, {"reconstructors": ["view-only"]})


def test_the_dialog_works_when_improcess_cannot_be_imported(qapp, monkeypatch):
    monkeypatch.setitem(sys.modules, "imswitch.improcess.plugins.user_plugins", None)
    dlg = _apply(copy.deepcopy(RICH_BLOCK))
    assert "Drop-in discovery is unavailable" in _texts(dlg)
    assert_json_identical(dlg.result_data, RICH_BLOCK)


def test_the_system_row_route_opens_the_improcess_dialog(qapp, monkeypatch):
    opened = []
    monkeypatch.setattr(
        editor.ImProcessSectionDialog, "exec_",
        lambda self: opened.append(type(self).__name__) or QDialog.Rejected,
    )
    panel = editor.PropertyEditor()
    panel.load_config_extras({"processing": {"reconstructors": ["view-only"]}})
    panel._open_section_schema("processing")
    assert opened == ["ImProcessSectionDialog"]


# ── the main window ─────────────────────────────────────────────────────────
@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    setup_dir = tmp_path / "imcontrol_setups"
    setup_dir.mkdir()
    monkeypatch.setattr(editor.MainWindow, "_OPTIONS_SEARCH_ROOTS", [tmp_path])
    monkeypatch.setattr(editor, "_default_setup_dir", lambda: setup_dir)
    monkeypatch.setattr(editor, "_user_template_dir", lambda: tmp_path / "templates")
    win = editor.MainWindow(start_folder=str(setup_dir))
    yield win
    # closing a modified window would ask what to do with the changes
    win._modified = False
    win._compare_modified = False
    win.close()


def _accept_untouched(monkeypatch):
    monkeypatch.setattr(
        editor.ImProcessSectionDialog, "exec_",
        lambda self: (self._try_apply(), self.result())[1],
    )


def test_configure_edit_and_remove_from_the_canvas(window, monkeypatch):
    _accept_untouched(monkeypatch)
    window._data.pop("processing", None)
    window._refresh_canvas()
    assert window._modified is False

    _button(window._canvas, "Configure…").click()
    assert_json_identical(window._data["processing"], editor._new_section_seed(PROCESSING))
    assert window._modified is True
    assert "Edit…" in _buttons(window._canvas) and "Remove" in _buttons(window._canvas)

    before = copy.deepcopy(window._data["processing"])
    _button(window._canvas, "Edit…").click()
    assert_json_identical(window._data["processing"], before)

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    _button(window._canvas, "Remove").click()
    assert "processing" in window._data

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    _button(window._canvas, "Remove").click()
    assert "processing" not in window._data
    assert "Configure…" in _buttons(window._canvas)


def test_a_change_from_the_system_card_route_redraws_the_canvas_card(window):
    window._refresh_canvas()
    window._data["processing"] = {"reconstructors": ["view-only"]}
    window._on_extras_modified()
    assert "Edit…" in _buttons(window._canvas)


# ── option labels ───────────────────────────────────────────────────────────
def _field(key):
    return editor._schema_fields(PROCESSING)[key]


def _rows(fw) -> dict:
    """``{id: (name, muted id text or None, description or None)}`` of a rich list."""
    box = fw._w
    out = {}
    for option_id in box.option_ids():
        check = box.checkbox(option_id)
        row = check.parentWidget()
        labels = [l.text() for l in row.findChildren(QLabel)]
        ident = option_id if option_id in labels else None
        description = next((t for t in labels if t != option_id), None)
        out[option_id] = (check.text(), ident, description)
    return out


def test_a_multiselect_shows_name_id_and_description_but_returns_ids(qapp):
    fw = editor.FieldWidget(_field("reconstructors"), ["view-only"])
    rows = _rows(fw)
    name, ident, description = rows["monalisa"]
    assert name == "MoNaLISA" and ident == "monalisa"
    assert description == "Unified Gaussian MoNaLISA reconstruction for rectangular, staggered and general lattices"
    # untouched: the file's value, as it was
    original = ["view-only"]
    fw = editor.FieldWidget(_field("reconstructors"), original)
    assert fw.get_value() is original and not fw.is_touched()
    fw._w.checkbox("monalisa").click()
    assert fw.is_touched()
    assert fw.get_value() == ["view-only", "monalisa"], "ids: the file's order, new ones after"


def test_ticking_keeps_the_files_order_so_the_startup_reconstructor_stays(qapp):
    """The first reconstructor listed is the one active at startup.

    The rows read in option order, but Apply must not reorder the file's list:
    ids the file had keep their order, newly ticked ones follow in option
    order, and unticking one removes only that one.
    """
    fw = editor.FieldWidget(_field("reconstructors"), ["view-only", "monalisa"])
    fw._w.checkbox("beadrec").click()
    assert fw.get_value() == ["view-only", "monalisa", "beadrec"]
    fw._w.checkbox("view-only").click()
    assert fw.get_value() == ["monalisa", "beadrec"]


def test_grouped_processors_have_headers_and_keep_unknown_ids(qapp):
    original = ["resize", "user.tiny-test"]
    fw = editor.FieldWidget(_field("processors"), original)
    box = fw._w
    headers = box.header_texts()
    assert "Transform" in headers and "Restoration" in headers
    assert headers[-1] == "Not known here (kept as written)"
    assert headers[:-1] == sorted(headers[:-1], key=str.lower), "categories read alphabetically"
    assert fw.get_value() is original, "untouched: the very object the file had"
    # the id the registry does not offer is listed, checked, and keeps its name
    assert box.checkbox("user.tiny-test").isChecked()
    assert box.checkbox("user.tiny-test").text() == "user.tiny-test"
    assert _rows(fw)["user.tiny-test"][2] is None
    # touch something unrelated: it survives
    box.checkbox("filter").click()
    value = fw.get_value()
    assert "user.tiny-test" in value and "resize" in value and "filter" in value
    ids = box.option_ids()
    assert value == ["resize", "user.tiny-test", "filter"], "the file's order, new ones after"
    assert ids[-1] == "user.tiny-test"


# ── the reconstructor ImProcess starts with ────────────────────────────────
def _combo(fw):
    combo = fw._w.primary_combo()
    assert combo is not None, "the reconstructors field has the 'Starts with' combo"
    return combo


def _items(combo) -> list:
    return [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())]


def _choose_in(combo, option_id):
    """What the user does: pick the entry in the combo."""
    index = combo.findData(option_id)
    assert index >= 0, f"{option_id} is not offered"
    combo.setCurrentIndex(index)
    combo.activated.emit(index)


def test_choosing_moves_the_chosen_one_to_the_front_and_touches_the_field(qapp):
    fw = editor.FieldWidget(_field("reconstructors"), ["view-only", "monalisa"])
    _choose_in(_combo(fw), "monalisa")
    assert fw.is_touched()
    assert fw.get_value() == ["monalisa", "view-only"]


def test_ticking_adds_to_the_combo_and_a_new_one_can_be_chosen_first(qapp):
    fw = editor.FieldWidget(_field("reconstructors"), ["view-only", "monalisa"])
    fw._w.checkbox("beadrec").click()
    combo = _combo(fw)
    assert [i for i, _ in _items(combo)] == ["view-only", "monalisa", "beadrec"], "at the end"
    assert combo.currentData() == "view-only", "ticking does not change the choice"
    assert fw.get_value() == ["view-only", "monalisa", "beadrec"]
    _choose_in(combo, "beadrec")
    assert fw.get_value() == ["beadrec", "view-only", "monalisa"], "the rest in the file's order"


def test_unticking_the_chosen_one_makes_the_first_remaining_chosen(qapp):
    fw = editor.FieldWidget(_field("reconstructors"), ["view-only", "monalisa", "beadrec"])
    _choose_in(_combo(fw), "beadrec")
    fw._w.checkbox("beadrec").click()
    combo = _combo(fw)
    assert [i for i, _ in _items(combo)] == ["view-only", "monalisa"]
    assert combo.currentData() == "view-only"
    assert fw.get_value() == ["view-only", "monalisa"]
    # ticking it again does not bring the old choice back
    fw._w.checkbox("beadrec").click()
    assert combo.currentData() == "view-only"
    assert fw.get_value() == ["view-only", "monalisa", "beadrec"]


def test_unticking_the_first_one_without_choosing_makes_the_next_one_first(qapp):
    fw = editor.FieldWidget(_field("reconstructors"), ["view-only", "monalisa"])
    fw._w.checkbox("view-only").click()
    assert _combo(fw).currentData() == "monalisa"
    assert fw.get_value() == ["monalisa"]


def test_with_nothing_ticked_the_combo_is_empty_and_disabled_and_apply_refuses(qapp):
    dlg = _dialog({"reconstructors": ["view-only"]})
    fw = dlg._field_widgets["reconstructors"]
    fw._w.checkbox("view-only").click()
    combo = _combo(fw)
    assert combo.count() == 0 and not combo.isEnabled()
    assert fw.get_value() == []
    dlg._try_apply()
    assert dlg.result() != QDialog.Accepted
    assert "reconstructors" in dlg._err_lbl.text().lower()
    fw._w.checkbox("monalisa").click()
    assert combo.isEnabled() and combo.currentData() == "monalisa"


def test_without_the_registries_there_is_no_combo_but_the_order_rule_holds(qapp):
    field = {k: v for k, v in _field("reconstructors").items() if k != "option_descriptions"}
    fw = editor.FieldWidget(field, ["monalisa", "view-only"])
    assert isinstance(fw._w, editor.QListWidget)
    assert not fw.findChildren(editor.QComboBox)
    texts = [fw._w.item(i).text() for i in range(fw._w.count())]
    fw._w.item(next(i for i, t in enumerate(texts) if t.endswith("(beadrec)"))
               ).setCheckState(Qt.Checked)
    assert fw.get_value() == ["monalisa", "view-only", "beadrec"]


def test_choosing_the_first_reconstructor_of_every_shipped_block_writes_the_block_as_it_was(qapp):
    for name in _distinct_blocks():
        block = WITH_BLOCK[name]
        dlg = _dialog(copy.deepcopy(block))
        combo = _combo(dlg._field_widgets["reconstructors"])
        listed = block.get("reconstructors")
        if isinstance(listed, list) and listed:
            assert combo.currentData() == listed[0], f"{name}: the combo opens on what ImProcess opens on"
            _choose_in(combo, listed[0])
            assert dlg._field_widgets["reconstructors"].is_touched(), name
        dlg._try_apply()
        assert dlg.result() == QDialog.Accepted, f"{name}: {dlg._err_lbl.text()}"
        assert_json_identical(dlg.result_data, block)


