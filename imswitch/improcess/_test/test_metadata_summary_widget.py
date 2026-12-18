"""The Metadata panel's Summary tab as a widget: tabs, layout, jumps, filter."""

import os

import h5py
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy import QtWidgets  # noqa: E402

from imswitch.improcess._test._summary_recordings import (  # noqa: E402
    camera_recording,
    device_state_attrs,
    participants_attrs,
    record,
    scan_attrs,
    scan_recording,
)
from imswitch.improcess.model.metadata_tree import (  # noqa: E402
    DEFAULT_LIMITS,
    metadata_tree_from_result,
    read_metadata_tree,
)
from imswitch.improcess.view.MetadataWidget import (  # noqa: E402
    _ICON_NAMES,
    _NODE_ROLE,
    MetadataWidget,
    _SummaryTable,
    summaryIcon,
)


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    root = tmp_path_factory.mktemp("summary_widget")
    foreign = root / "foreign.h5"
    with h5py.File(foreign, "w") as handle:
        handle.attrs["instrument"] = "someone else's"
        group = handle.create_group("Camera")
        group.create_dataset("data", data=np.zeros((2, 3, 4), np.uint16))
        group.create_group("metadata").create_group("lasers").attrs["488 Laser"] = 12.5
    old = root / "old.h5"
    with h5py.File(old, "w") as handle:
        handle.create_dataset("Camera", data=np.zeros((3, 8, 8), np.uint16))
        handle.attrs.update({"Detector:Camera:Model": "ORCA", "Laser:488:Value": 10, "Rec:Mode": "SpecFrames"})
    return {
        "scan": scan_recording(root / "scan.h5"),
        "camera": camera_recording(root / "camera.h5", frames=20, written=12),
        "multi": record(root / "multi.h5", {"APD": scan_attrs("APD"), "APD 2": scan_attrs("APD 2")},
                        single_file=True),
        "old": old,
        "foreign": foreign,
        "new": record(root / "new.h5", {"APD": {**participants_attrs("APD"), **device_state_attrs()}}),
        "new-tiff": record(root / "new.ome.tiff", {"APD": {**participants_attrs("APD"), **device_state_attrs()}},
                           fmt="tiff"),
    }


@pytest.fixture(scope="module")
def result_tree(files):
    from imswitch.improcess.workflows import Process, Reconstruct, Save, Source, Workflow, bootstrap_registry, run

    registry = bootstrap_registry(user_plugins=False)
    workflow = Workflow("w", [
        Source("raw", path=str(files["scan"])),
        Reconstruct("view", "view-only", inputs=["raw"]),
        Process("blur", "filter", {"method": "gaussian", "radius": 1.0}, inputs=["view"]),
        Save("out", input="blur", fmt="hdf5"),
    ])
    with run(workflow, registry=registry, out_dir=files["scan"].parent / "out") as report:
        return metadata_tree_from_result(report.result("blur"))


def _widget(qtbot, tree=None, width=900, height=900):
    widget = MetadataWidget()
    qtbot.addWidget(widget)
    widget.resize(width, height)
    widget.show()
    if tree is not None:
        widget.setMetadataTree(tree, sourceLabel=tree.name)
    QtWidgets.QApplication.processEvents()
    return widget


def _tree_items(widget):
    found = []
    stack = [widget.tree.topLevelItem(index) for index in range(widget.tree.topLevelItemCount())]
    while stack:
        item = stack.pop()
        found.append(item)
        stack.extend(item.child(index) for index in range(item.childCount()))
    return found


def _cell(widget, card_title, first_column, row_name, column):
    for frame in widget.summaryView.cardFrames():
        if frame.card.title != card_title:
            continue
        for table in frame.card.tables:
            if table.columns[0] == first_column:
                for row in table.rows:
                    if row[0].text == row_name:
                        return row[table.columns.index(column)]
    raise AssertionError((card_title, row_name, column))


# -- tabs ----------------------------------------------------------------------------

def test_a_recording_opens_on_the_summary_with_the_raw_tree_behind_it(qtbot, files):
    widget = _widget(qtbot, read_metadata_tree(files["scan"]))
    assert widget.tabs.tabBar().isVisible()
    assert [widget.tabs.tabText(index) for index in range(2)] == ["Summary", "All metadata"]
    assert widget.tabs.currentWidget() is widget.summaryView
    titles = [frame.card.title for frame in widget.summaryView.cardFrames()]
    assert titles[:4] == ["Acquisition", "Image", "Scan", "Lasers"]
    assert widget.copyButton.text() == "Copy summary"


def test_a_foreign_file_gets_the_raw_tree_only_and_unchanged(qtbot, files):
    tree = read_metadata_tree(files["foreign"])
    widget = _widget(qtbot, tree)
    assert not widget.tabs.tabBar().isVisible()
    assert widget.tabs.currentWidget() is widget.tree
    assert widget.currentSummary() is None and widget.summaryText() == ""
    # Every node, as the tree has always shown it: name, value, type.
    expected, stack = [], [tree]
    while stack:
        node = stack.pop()
        expected.append((node.name, node.display_value(DEFAULT_LIMITS), node.detail))
        stack.extend(node.children)
    shown = [(item.text(0), item.text(1), item.text(2)) for item in _tree_items(widget)]
    assert sorted(shown) == sorted(expected)
    assert widget.copyButton.text() == "Copy"
    import json

    assert "summary" not in json.loads(widget.toJson())


# -- from a summary value to its raw key -----------------------------------------------

def test_show_in_all_metadata_selects_the_key(qtbot, files):
    widget = _widget(qtbot, read_metadata_tree(files["scan"]))
    cell = _cell(widget, "Lasers", "Laser", "405 (ON)", "Live power")
    widget.summaryView.cellAction(cell, "show")
    assert widget.tabs.currentWidget() is widget.tree
    item = widget.tree.currentItem()
    assert item is not None and item.isSelected()
    node = item.data(0, _NODE_ROLE)
    assert node.path == cell.paths[0] == "APD/metadata/Laser/405 (ON):Value"
    assert item.text(0) == "405 (ON):Value" and item.text(1) == "12.5"
    parent = item.parent()
    while parent is not None:
        assert parent.isExpanded()
        parent = parent.parent()


def test_show_in_all_metadata_for_the_original_recording_of_a_result(qtbot, result_tree):
    widget = _widget(qtbot, result_tree)
    summary = widget.currentSummary()
    assert summary.reader == "improcess-result"
    cell = _cell(widget, "Lasers", "Laser", "488 (EXC)", "Scan power")
    widget.summaryView.cellAction(cell, "show")
    node = widget.tree.currentItem().data(0, _NODE_ROLE)
    assert node.path.startswith("/provenance/recording_metadata/")
    assert node.path.endswith("/attrs/Laser:488 (EXC):ScanValue")


def test_copy_value_and_key(qtbot, files):
    widget = _widget(qtbot, read_metadata_tree(files["scan"]))
    cell = _cell(widget, "Lasers", "Laser", "488 (EXC)", "Scan power")
    widget.summaryView.cellAction(cell, "copy-value")
    assert QtWidgets.QApplication.clipboard().text() == "31 mW (follows Live)"
    widget.summaryView.cellAction(cell, "copy-key")
    assert "Laser:488 (EXC):ScanValue" in QtWidgets.QApplication.clipboard().text().splitlines()


# -- filter, export --------------------------------------------------------------------

def test_the_filter_applies_to_both_tabs(qtbot, files):
    widget = _widget(qtbot, read_metadata_tree(files["scan"]))
    widget.filterEdit.setText("sequence_time")       # a raw key: finds its summary values
    QtWidgets.QApplication.processEvents()
    visible = [frame for frame in widget.summaryView.cardFrames() if frame.isVisible()]
    assert [frame.card.title for frame in visible] == ["Scan"]
    fields = visible[0].tables[0]
    shown = [fields.rowCells(row)[0].text for row in range(fields.rowCount()) if not fields.isRowHidden(row)]
    assert shown == ["Pixel dwell", "TTL sequence time"]
    assert "summary values match" in widget.statusLabel.text()
    # The raw tree is filtered by the same text.
    hits = [item for item in _tree_items(widget) if not item.isHidden() and "sequence_time" in item.text(0)]
    assert hits and any(item.isHidden() for item in _tree_items(widget))
    # A summary word finds its card.
    widget.filterEdit.setText("dwell")
    QtWidgets.QApplication.processEvents()
    assert [frame.card.title for frame in widget.summaryView.cardFrames() if frame.isVisible()] == ["Scan"]
    widget.filterEdit.setText("")
    QtWidgets.QApplication.processEvents()
    assert all(frame.isVisible() for frame in widget.summaryView.cardFrames())


def test_copy_summary_and_export_carry_the_summary(qtbot, files):
    import json

    widget = _widget(qtbot, read_metadata_tree(files["scan"]))
    widget.copyButton.click()
    text = QtWidgets.QApplication.clipboard().text()
    assert text.startswith("Summary: scan.h5") and "Pixel dwell" in text and "20 µs" in text
    payload = json.loads(widget.toJson())
    assert payload["summary"]["reader"] == "imswitch-recording"
    assert "children" in payload or "name" in payload     # the tree's own keys are still there


# -- following the current item ------------------------------------------------------

def test_following_the_current_item_swaps_the_summary_and_keeps_the_tab(qtbot, files):
    widget = _widget(qtbot, read_metadata_tree(files["scan"]))
    assert widget.currentSummary().title == "scan.h5"
    widget.setMetadataTree(read_metadata_tree(files["camera"]))
    QtWidgets.QApplication.processEvents()
    assert widget.currentSummary().title == "camera.h5"
    assert not any(frame.card.title == "Scan" for frame in widget.summaryView.cardFrames())
    # The user picks All metadata: following the next item keeps them there.
    widget.tabs.setCurrentIndex(1)
    widget.setMetadataTree(read_metadata_tree(files["scan"]))
    assert widget.tabs.currentWidget() is widget.tree
    widget.setMetadataTree(read_metadata_tree(files["foreign"]))
    assert not widget.tabs.tabBar().isVisible()
    widget.setMetadataTree(None)
    assert widget.currentSummary() is None


def test_a_multi_detector_file_opens_on_the_item_shown_and_switches(qtbot, files):
    tree = read_metadata_tree(files["multi"])
    widget = _widget(qtbot)
    widget.setMetadataTree(tree, dataset="APD 2")
    view = widget.summaryView
    assert view.currentSection() == 1
    assert [view.selector.itemText(index) for index in range(view.selector.count())] == ["APD", "APD 2"]
    assert "Detector          APD 2" in widget.summaryText()
    view.setSection(0)
    QtWidgets.QApplication.processEvents()
    assert view.currentSection() == 0
    assert "Detector          APD\n" in widget.summaryText()


def test_quick_switching_raises_nothing(qtbot, files, result_tree):
    trees = [read_metadata_tree(files[name]) for name in ("scan", "camera", "multi", "old", "foreign")]
    trees.append(result_tree)
    widget = _widget(qtbot)
    for round_ in range(4):
        for tree in trees:
            widget.setMetadataTree(tree)
            if widget.currentSummary() is not None and len(widget.currentSummary().sections) > 1:
                widget.summaryView.setSection(1 - widget.summaryView.currentSection())
            widget.resize(380 if round_ % 2 else 900, 700)
            QtWidgets.QApplication.processEvents()
    widget.filterEdit.setText("laser")
    for tree in trees:
        widget.setMetadataTree(tree)
        QtWidgets.QApplication.processEvents()


# -- layout ------------------------------------------------------------------------------

@pytest.mark.parametrize("width", [380, 900])
@pytest.mark.parametrize("name", ["scan", "camera", "multi", "old", "new", "new-tiff", "result"])
def test_no_card_scrolls_sideways_or_hides_a_row(qtbot, files, result_tree, name, width):
    tree = result_tree if name == "result" else read_metadata_tree(files[name])
    widget = _widget(qtbot, tree, width=width, height=1200)
    view = widget.summaryView
    assert not view.scroll.horizontalScrollBar().isVisible()
    content = view.scroll.widget()
    assert content.width() <= view.scroll.viewport().width()
    for frame in view.cardFrames():
        assert not [bar for bar in frame.findChildren(QtWidgets.QScrollBar) if bar.isVisible()]
        for table in frame.tables:
            if not table.isVisible():
                continue
            assert table.geometry().right() <= frame.contentsRect().right()
            # Every row is painted (the missing-X-row defect) and nothing is cut short.
            assert table.paintedRows() == [row for row in range(table.rowCount()) if not table.isRowHidden(row)]
            if frame.card.icon != "other":
                assert table.elidedCells() == [], (frame.card.title, width)
            assert table.height() == table.heightForWidth(table.width())


def test_narrow_tables_fold_columns_instead_of_scrolling(qtbot, files):
    # At every panel width the table is no wider than its card; in the
    # compact 380 px panel the laser table already folds its last columns,
    # and the table itself folds when given less room than its columns need.
    for width in (380, 300):
        widget = _widget(qtbot, read_metadata_tree(files["scan"]), width=width)
        lasers = next(frame for frame in widget.summaryView.cardFrames() if frame.card.title == "Lasers")
        table = next(table for table in lasers.tables if table.columnTitles()[0] == "Laser")
        assert table.width() <= lasers.width(), f"the laser table is wider than its card at {width} px"
        if width == 380:
            assert table.foldedColumns(), "the laser table is wider than a 380 px card"
    plan = table._plan(160)
    assert any(info.get("folded") for _rect, _cell, info in plan.cells), \
        "the laser table does not fold its columns in 160 px"
    wide = _widget(qtbot, read_metadata_tree(files["scan"]), width=1600)
    lasers = next(frame for frame in wide.summaryView.cardFrames() if frame.card.title == "Lasers")
    assert next(t for t in lasers.tables if t.columnTitles()[0] == "Laser").foldedColumns() == []


def test_cards_flow_into_two_columns_when_wide(qtbot, files):
    widget = _widget(qtbot, read_metadata_tree(files["scan"]), width=900)
    frames = {frame.card.title: frame for frame in widget.summaryView.cardFrames()}
    assert frames["Acquisition"].x() != frames["Image"].x()
    narrow = _widget(qtbot, read_metadata_tree(files["scan"]), width=380)
    frames = {frame.card.title: frame for frame in narrow.summaryView.cardFrames()}
    assert frames["Acquisition"].x() == frames["Image"].x()
    assert frames["Acquisition"].y() < frames["Image"].y() < frames["Scan"].y() < frames["Lasers"].y()


def test_icons_load_offscreen(qtbot, files):
    widget = _widget(qtbot, read_metadata_tree(files["scan"]))
    for icon_id in _ICON_NAMES:
        assert not summaryIcon(icon_id, "#888888", widget).pixmap(16, 16).isNull(), icon_id
    for frame in widget.summaryView.cardFrames():
        icons = [label for label in frame.findChildren(QtWidgets.QLabel)
                 if label.pixmap() is not None and not label.pixmap().isNull()]
        assert icons, frame.card.title
    assert widget.summaryView.findChildren(_SummaryTable)


# -- the controller: following the current data item ------------------------------------

class _Signal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in list(self._slots):
            slot(*args)


class _CommChannel:
    def __init__(self):
        self.sigCurrentDataChanged = _Signal()


class _DataObj:
    def __init__(self, path, dataset=None):
        self.dataPath = str(path)
        self.name = os.path.basename(str(path))
        self.datasetName = dataset
        self._file = None


def test_the_controller_follows_the_current_item_and_its_detector(qtbot, files):
    from imswitch.improcess.controller.MetadataController import MetadataController

    widget = _widget(qtbot)
    channel = _CommChannel()
    MetadataController(commChannel=channel, widget=widget, factory=None, moduleCommChannel=None)
    channel.sigCurrentDataChanged.emit(_DataObj(files["multi"], "APD 2"))
    assert widget.summaryView.currentSection() == 1
    channel.sigCurrentDataChanged.emit(_DataObj(files["camera"], "Camera"))
    assert widget.currentSummary().title == "camera.h5"
    channel.sigCurrentDataChanged.emit(_DataObj(files["foreign"]))
    assert widget.currentSummary() is None and not widget.tabs.tabBar().isVisible()


def test_a_saved_table_shows_its_provenance_from_the_companion_file(qtbot, files):
    from imswitch.improcess.controller.MetadataController import MetadataController
    from imswitch.improcess.workflows import Process, Reconstruct, Save, Source, Workflow, bootstrap_registry, run

    workflow = Workflow("w", [
        Source("raw", path=str(files["scan"])),
        Reconstruct("view", "view-only", inputs=["raw"]),
        Process("mean", "python", {"code": "out = float(data.mean())"}, inputs=["view"]),
        Save("out", input="mean", fmt="csv"),
    ])
    with run(workflow, registry=bootstrap_registry(user_plugins=False),
             out_dir=files["scan"].parent / "csv") as report:
        table = report.receipts[0].primary
    widget = _widget(qtbot)
    controller = MetadataController(commChannel=_CommChannel(), widget=widget, factory=None,
                                    moduleCommChannel=None)
    controller._requestPath = lambda: str(table)        # what the file chooser would return
    controller.openFile()
    summary = widget.currentSummary()
    assert summary is not None and summary.reader == "improcess-result"
    assert summary.sections[summary.default_section].heading == "Original recording: scan.h5 (APD)"


def test_the_new_cards_render_with_their_icons_and_a_jump_to_the_raw_key(qtbot, files):
    widget = _widget(qtbot, read_metadata_tree(files["new"]), width=900, height=1400)
    frames = {frame.card.title: frame for frame in widget.summaryView.cardFrames()}
    for title in ("Took part", "Lasers", "Detectors", "SLM", "Focus lock", "Setup mode"):
        assert title in frames, sorted(frames)
    assert all(frames[title].card.icon for title in ("Took part", "SLM", "Focus lock", "Setup mode"))
    text = widget.summaryText()
    assert "Gate driven, no light" in text and "Not part of this recording" in text
    widget.tabs.setCurrentWidget(widget.summaryView)
    cell = dict(frames["Focus lock"].card.fields)["Set point"]
    assert cell.paths
    assert widget.showInAllMetadata(cell.paths[0])
    assert widget.tabs.currentWidget() is widget.tree


def test_an_ome_tiff_recording_opens_on_the_summary(qtbot, files):
    widget = _widget(qtbot, read_metadata_tree(files["new-tiff"]))
    assert widget.summaryView.cardFrames()
    assert widget.tabs.currentWidget() is widget.summaryView
