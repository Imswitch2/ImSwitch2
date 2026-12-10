"""The results list folded by source."""
from types import SimpleNamespace

import pytest
from qtpy import QtCore, QtWidgets

from imswitch.improcess.model.result_groups import (
    category_key, fold_plan, folded_text, group_key, source_key,
)
from imswitch.improcess.view.ContentDelegate import FOLDED_TEXT_ROLE
from imswitch.improcess.view.ReconstructionView import ReconstructionView


def _result(name, *sources):
    """A stand-in result descending from the files (or bare node ids) ``sources``."""
    nodes = {}
    for index, source in enumerate(sources):
        if source.startswith("/"):
            nodes[f"{name}-s{index}"] = {"op": "source", "source": {"path": source}}
        else:
            nodes[source] = {"op": "source", "source": {}}
    nodes[f"{name}-p"] = {"op": "process"}
    metadata = {"provenance": {"nodes": nodes, "output": {"node": f"{name}-p", "port": "out"}}}
    return SimpleNamespace(name=name, metadata=metadata if sources else {})


def test_the_source_is_the_file_when_recorded_else_the_node():
    assert source_key(_result("a", "/x.h5")) == source_key(_result("b", "/x.h5"))
    assert source_key(_result("a", "/x.h5")) != source_key(_result("b", "/y.h5"))
    assert source_key(_result("a", "n1")) == source_key(_result("b", "n1"))
    assert source_key(_result("a", "n1")) != source_key(_result("b", "n2"))
    assert source_key(_result("merged", "/x.h5", "/y.h5")) not in (
        source_key(_result("a", "/x.h5")), source_key(_result("b", "/y.h5")))
    assert source_key(_result("no graph")) is None
    assert source_key(object()) is None


def test_the_current_group_is_open_and_the_others_show_their_newest():
    keys = ["x", "x", "y", "y", "y", None, "z", None]
    visible, folded = fold_plan(keys, 1)
    assert visible == [True, True, False, False, True, True, True, True]
    assert folded == {4: 3}
    visible, folded = fold_plan(keys, 2)
    assert visible == [False, True, True, True, True, True, True, True]
    assert folded == {1: 2}
    # Nothing current, or a row without a source: every group is folded.
    assert fold_plan(keys, None) == fold_plan(keys, 5)
    assert fold_plan(keys, None)[1] == {1: 2, 4: 3}
    assert fold_plan([], None) == ([], {})


def test_the_folded_entry_says_how_many_it_stands_for():
    assert folded_text(4, "source", ("path:/a.h5",)) == "▸ 4 from this source"
    assert folded_text(3, "category", "Good") == "▸ 3 in Good"


def test_the_category_is_what_the_sorter_recorded():
    sorted_ = SimpleNamespace(metadata={"sort_category": "Good"})
    assert category_key(sorted_) == "Good" and group_key(sorted_, "category") == "Good"
    assert category_key(SimpleNamespace(metadata={})) is None
    assert category_key(object()) is None
    assert group_key(sorted_, "") is None and group_key(sorted_, "source") is None


class _Pane(QtWidgets.QWidget):
    """The list with the shipping list methods of ReconstructionView."""

    sigResultsRemoved = QtCore.Signal()
    for _name in ("addNamedData", "replaceData", "removeData", "removeResults", "_takeRows",
                  "selectData", "setGrouping", "grouping", "_refold", "_deselectFolded"):
        locals()[_name] = getattr(ReconstructionView, _name)

    def __init__(self):
        super().__init__()
        self.reconList = QtWidgets.QListWidget(self)
        self.reconList.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.groupCombo = QtWidgets.QComboBox(self)
        for mode in ("", "source", "category"):
            self.groupCombo.addItem(mode or "off", mode)
        self.groupCombo.currentIndexChanged.connect(
            lambda _index: self.setGrouping(self.groupCombo.currentData()))
        self._grouping = ""
        self._refolding = False
        self.reconList.currentItemChanged.connect(self._refold)
        self.reconList.model().rowsInserted.connect(self._refold)
        self.reconList.model().rowsRemoved.connect(self._refold)
        self.reconList.itemChanged.connect(self._refold)
        self.reconList.itemSelectionChanged.connect(self._deselectFolded)

    def shown(self):
        return [self.reconList.item(row).text() for row in range(self.reconList.count())
                if not self.reconList.item(row).isHidden()]

    def count(self, name):
        for row in range(self.reconList.count()):
            if self.reconList.item(row).text() == name:
                return self.reconList.item(row).data(FOLDED_TEXT_ROLE)
        raise KeyError(name)


@pytest.fixture
def pane(qtbot):
    pane = _Pane()
    qtbot.addWidget(pane)
    pane.results = {}
    for name, source in (("a0", "/a.h5"), ("a1", "/a.h5"), ("b0", "/b.h5"),
                         ("b1", "/b.h5"), ("b2", "/b.h5"), ("loose", None)):
        result = _result(name, source) if source else _result(name)
        pane.results[name] = result
        pane.addNamedData(result, name)
    pane.selectData(pane.results["b2"])
    return pane


def test_the_list_folds_and_unfolds_with_the_selection(pane):
    assert pane.shown() == ["a0", "a1", "b0", "b1", "b2", "loose"]      # off: everything
    pane.groupCombo.setCurrentIndex(1)
    assert pane.grouping() == "source"
    assert pane.shown() == ["a1", "b0", "b1", "b2", "loose"]
    assert pane.count("a1") == "▸ 2 from this source" and pane.count("b2") is None
    pane.selectData(pane.results["a1"])                                  # the folded entry
    assert pane.shown() == ["a0", "a1", "b2", "loose"]
    assert pane.count("b2") == "▸ 3 from this source" and pane.count("a1") is None
    pane.selectData(pane.results["b0"])                                  # a folded-away result
    assert pane.shown() == ["a1", "b0", "b1", "b2", "loose"]
    pane.groupCombo.setCurrentIndex(0)
    assert pane.shown() == ["a0", "a1", "b0", "b1", "b2", "loose"]
    assert pane.count("a1") is None


def test_a_new_result_joins_its_source_and_a_removed_one_leaves_it(pane):
    pane.setGrouping("source")
    new = _result("a2", "/a.h5")
    pane.addNamedData(new, "a2")                                         # becomes current
    assert pane.shown() == ["a0", "a1", "b2", "loose", "a2"]
    assert pane.count("b2") == "▸ 3 from this source"
    pane.selectData(pane.results["loose"])
    assert pane.shown() == ["b2", "loose", "a2"] and pane.count("a2") == "▸ 3 from this source"
    pane.removeData(new)
    assert "a1" in pane.shown() and pane.count("a1") == "▸ 2 from this source"
    assert pane.reconList.count() == 6                                   # nothing else went


def test_select_all_leaves_folded_entries_alone(pane):
    pane.setGrouping("source")                                           # b open, a folded
    pane.reconList.selectAll()
    selected = sorted(item.text() for item in pane.reconList.selectedItems())
    assert selected == ["a1", "b0", "b1", "b2", "loose"]


def test_the_list_folds_by_sort_category_and_follows_a_relabel(pane):
    for name, category in (("a0", "Good"), ("b0", "Good"), ("a1", "Bad"), ("b1", "Bad")):
        pane.results[name].metadata["sort_category"] = category
    pane.setGrouping("category")
    pane.selectData(pane.results["a0"])
    # Good is open; Bad shows its newest; never-sorted results always show.
    assert pane.shown() == ["a0", "b0", "b1", "b2", "loose"]
    assert pane.count("b1") == "▸ 2 in Bad"
    # The Sorter files one more under Bad: metadata first, then the new label.
    pane.results["b2"].metadata["sort_category"] = "Bad"
    pane.replaceData(pane.results["b2"], pane.results["b2"], "b2 [Bad]")
    assert pane.shown() == ["a0", "b0", "b2 [Bad]", "loose"]
    assert pane.count("b2 [Bad]") == "▸ 3 in Bad"
    pane.setGrouping("nonsense")
    assert pane.grouping() == "" and len(pane.shown()) == 6
