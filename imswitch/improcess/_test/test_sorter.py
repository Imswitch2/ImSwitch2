"""The Sorter panel: a key per category, the next item, nothing changed before Apply.

The model (decisions, Back, the plans) is checked on its own; the panel and
its controller with the real list-pane methods (``ReconstructionView``'s
``removeResults``/``replaceData`` on a real ``QListWidget``) and the real
``ReconstructionViewController`` list methods. No napari viewer is built (one
cannot be offscreen); a plain widget stands in for it as a key target.
"""

import os
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy import QtCore, QtGui, QtWidgets  # noqa: E402

from imswitch.improcess.controller.ReconstructionViewController import (  # noqa: E402
    ReconstructionViewController,
)
from imswitch.improcess.controller.SorterController import SorterController  # noqa: E402
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.sorter import (  # noqa: E402
    MODE_STACK,
    SortSession,
    default_category_names,
    key_bindings,
    sortable_axes,
)
from imswitch.improcess.processors.stack_subset.processor import planes_result  # noqa: E402
from imswitch.improcess.view.ReconstructionView import ReconstructionView  # noqa: E402
from imswitch.improcess.view.SorterWidget import SorterWidget  # noqa: E402


# -- model ---------------------------------------------------------------------


def test_two_categories_are_remove_and_keep_on_left_and_right():
    assert default_category_names(2) == ["Remove", "Keep"]
    assert key_bindings(2) == {"1": 0, "2": 1, "Left": 0, "Right": 1}
    assert default_category_names(3) == ["Category 1", "Category 2", "Category 3"]
    assert key_bindings(3)["Right"] == 2 and key_bindings(3)["3"] == 2


def test_decide_advances_and_back_lets_a_decision_be_changed():
    session = SortSession(3, ["Remove", "Keep"])
    session.decide(1)
    session.decide(0)
    assert session.position == 2 and session.progress_text() == "3 / 3"
    assert session.back() and session.current == 1
    session.decide(1)
    assert session.decisions == [1, 1, None]
    assert session.counts_text() == "Remove: 0 · Keep: 2 · not sorted: 1"


def test_results_plan_with_two_categories_removes_only_remove():
    session = SortSession(4, ["Remove", "Keep"])
    for category in (0, 1, 0):
        session.decide(category)
    plan = session.results_plan(first_removes=True)
    assert plan.remove == [0, 2] and plan.label == {} and plan.unsorted == [3]


def test_results_plan_with_three_categories_labels_and_removes_only_when_asked():
    session = SortSession(3, ["A", "B", "C"])
    for category in (0, 2, 1):
        session.decide(category)
    assert session.results_plan(first_removes=False).remove == []
    assert session.results_plan(first_removes=False).label == {0: "A", 1: "C", 2: "B"}
    plan = session.results_plan(first_removes=True)
    assert plan.remove == [0] and plan.label == {1: "C", 2: "B"}


def test_stack_plan_keeps_original_order_and_reports_early_apply():
    session = SortSession(6, ["A", "B", "C"])
    for category in (2, 0, 2, 1):
        session.decide(category)
    plan = session.stack_plan(first_removes=False, source_name="cells")
    assert [(s.name, s.planes) for s in plan.substacks] == [
        ("cells – A", [1]), ("cells – B", [3]), ("cells – C", [0, 2]),
    ]
    assert plan.unsorted == [4, 5]
    two = SortSession(3, ["Remove", "Keep"])
    two.decide(1), two.decide(0), two.decide(1)
    plan = two.stack_plan(first_removes=True, source_name="s")
    assert [s.planes for s in plan.substacks] == [[0, 2]] and plan.discarded == [1]


def test_sortable_axes_skip_the_image_plane_and_single_planes():
    assert sortable_axes((4, 1, 8, 9), ["T", "C", "Y", "X"]) == [(0, "T")]
    assert sortable_axes((8, 9), ["Y", "X"]) == []


# -- panel and controller -------------------------------------------------------


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


_PANELS = []


@pytest.fixture(autouse=True)
def _end_every_pass():
    """A test that leaves a pass running must not leave its key filter on
    the application for the tests after it."""
    yield
    while _PANELS:
        _PANELS.pop().setRunning(False)


class _Pane(QtWidgets.QWidget):
    """The results list with the shipping list methods of ReconstructionView."""

    sigResultsRemoved = QtCore.Signal()
    addNamedData = ReconstructionView.addNamedData
    replaceData = ReconstructionView.replaceData
    removeResults = ReconstructionView.removeResults
    _takeRows = ReconstructionView._takeRows
    getAllItemDatas = ReconstructionView.getAllItemDatas
    getCurrentItemData = ReconstructionView.getCurrentItemData
    selectData = ReconstructionView.selectData

    def __init__(self):
        super().__init__()
        self.reconList = QtWidgets.QListWidget(self)
        self.moves = []

    def moveDimStep(self, axis, step):
        self.moves.append((axis, step))


class _Channel(QtCore.QObject):
    sigCurrentResultChanged = QtCore.Signal(object)
    sigResultProduced = QtCore.Signal(object, str)
    sigResultsChanged = QtCore.Signal()


class _Recon:
    """The list methods of the real ReconstructionViewController on a pane."""

    selectResult = ReconstructionViewController.selectResult
    removeResults = ReconstructionViewController.removeResults
    relabelResult = ReconstructionViewController.relabelResult
    showPlane = ReconstructionViewController.showPlane
    getAllResults = ReconstructionViewController.getAllResults
    getActiveResult = ReconstructionViewController.getActiveResult

    def __init__(self, pane, channel, displayedAxisLabels=()):
        self._widget = pane
        self._commChannel = channel
        self._displayedAxisLabels = list(displayedAxisLabels)


def _result(name, data, labels=("Z", "Y", "X"), scales=None):
    return ArrayProcessingResult(
        name, data, list(labels),
        axis_scales=list(scales) if scales else None, scale_unit="um",
    )


def _rig(qapp, results, displayed=("Z", "Y", "X"), confirm=lambda *_: True, sessionController=None):
    pane, channel = _Pane(), _Channel()
    for result in results:
        pane.addNamedData(result, result.name)
    viewer = QtWidgets.QWidget()
    viewer.keys = []
    viewer.keyPressEvent = lambda event: viewer.keys.append(event.key())
    viewer.setFocusPolicy(QtCore.Qt.StrongFocus)
    widget = SorterWidget()
    _PANELS.append(widget)
    recon = _Recon(pane, channel, displayed)
    produced = []
    channel.sigResultProduced.connect(lambda result, name: produced.append(result))
    controller = SorterController(
        channel, widget=widget, factory=None, moduleCommChannel=None,
        reconstructionController=recon, keyScope=[viewer], confirm=confirm,
        sessionController=sessionController,
    )
    return SimpleNamespace(pane=pane, channel=channel, viewer=viewer, widget=widget,
                           controller=controller, produced=produced)


def _names(pane):
    return [name for name, _result in pane.getAllItemDatas()]


def test_keys_do_nothing_until_start(qapp, qtbot):
    rig = _rig(qapp, [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(3)])
    qtbot.addWidget(rig.widget)
    qtbot.keyClick(rig.viewer, QtCore.Qt.Key_Right)
    qtbot.keyClick(rig.widget, QtCore.Qt.Key_Left)
    assert rig.controller.session is None
    assert rig.viewer.keys == [QtCore.Qt.Key_Right]  # the viewer kept its key


def test_a_key_sorts_once_advances_and_is_not_seen_by_the_viewer(qapp, qtbot):
    results = [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(3)]
    rig = _rig(qapp, results)
    qtbot.addWidget(rig.widget)
    rig.widget.startButton.click()
    assert rig.pane.getCurrentItemData() is results[0]
    qtbot.keyClick(rig.viewer, QtCore.Qt.Key_Right)
    assert rig.controller.session.decisions == [1, None, None]
    assert rig.pane.getCurrentItemData() is results[1]
    assert rig.viewer.keys == []
    assert rig.widget.progressLabel.text() == "2 / 3"
    # A held key (auto-repeat) does not sort the next item too.
    held = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_Left,
                           QtCore.Qt.NoModifier, "", True)
    QtWidgets.QApplication.sendEvent(rig.viewer, held)
    assert rig.controller.session.decisions == [1, None, None]
    qtbot.keyClick(rig.widget, QtCore.Qt.Key_Backspace)
    assert rig.controller.session.position == 0
    rig.widget.cancelButton.click()
    qtbot.keyClick(rig.viewer, QtCore.Qt.Key_Right)
    assert rig.viewer.keys == [QtCore.Qt.Key_Right]  # filter gone after the pass
    assert _names(rig.pane) == ["r0", "r1", "r2"]


def test_a_key_aimed_elsewhere_is_left_alone_while_sorting(qapp, qtbot):
    rig = _rig(qapp, [_result("r0", np.zeros((2, 4, 4)))])
    other = QtWidgets.QLineEdit()
    qtbot.addWidget(other)
    rig.widget.startButton.click()
    other.setText("ab")
    other.setCursorPosition(2)
    qtbot.keyClick(other, QtCore.Qt.Key_Left)
    assert other.cursorPosition() == 1
    assert rig.controller.session.decisions == [None]


def test_data_object_apply_removes_only_remove_and_touches_no_file(qapp, qtbot, tmp_path):
    files = [tmp_path / f"r{i}.tif" for i in range(4)]
    for path in files:
        path.write_bytes(b"x")
    results = [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(4)]
    asked = []
    rig = _rig(qapp, results, confirm=lambda _p, count, total: asked.append((count, total)) or True)
    rig.widget.startButton.click()
    for key in (QtCore.Qt.Key_Left, QtCore.Qt.Key_Right, QtCore.Qt.Key_1):
        qtbot.keyClick(rig.widget, key)
    rig.widget.applyButton.click()  # early: r3 is not sorted
    assert asked == [(2, 4)]
    assert _names(rig.pane) == ["r1", "r3"]
    assert all(path.exists() for path in files)
    assert "1 not sorted" in rig.widget.summaryLabel.text()
    assert not rig.widget.isRunning()


def test_a_refused_confirmation_changes_nothing_and_keeps_sorting(qapp, qtbot):
    results = [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(2)]
    rig = _rig(qapp, results, confirm=lambda *_: False)
    rig.widget.startButton.click()
    qtbot.keyClick(rig.widget, QtCore.Qt.Key_Left)
    qtbot.keyClick(rig.widget, QtCore.Qt.Key_Left)
    qtbot.keyClick(rig.widget, QtCore.Qt.Key_Return)  # Apply, refused
    assert _names(rig.pane) == ["r0", "r1"] and rig.widget.isRunning()
    assert rig.widget.isAwaitingApply() and rig.controller.session.finished


def test_three_categories_label_results_instead_of_removing(qapp, qtbot):
    results = [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(3)]
    rig = _rig(qapp, results)
    rig.widget.setCategoryCount(3)
    assert not rig.widget.firstRemovesCheck.isChecked()
    rig.widget.startButton.click()
    for key in (QtCore.Qt.Key_3, QtCore.Qt.Key_Left, QtCore.Qt.Key_2):
        qtbot.keyClick(rig.widget, key)
    assert _names(rig.pane) == ["r0", "r1", "r2"]  # nothing before Apply
    rig.widget.applyButton.click()
    assert _names(rig.pane) == ["r0 [Category 3]", "r1 [Category 1]", "r2 [Category 2]"]
    assert results[0].metadata["sort_category"] == "Category 3"


def test_stack_split_keeps_order_and_calibration(qapp, qtbot):
    data = np.arange(5 * 3 * 4, dtype=np.uint16).reshape(5, 3, 4)
    source = _result("cells", data, scales=(0.5, 0.1, 0.1))
    rig = _rig(qapp, [source])
    rig.widget.setCategoryCount(3)
    rig.widget.setMode(MODE_STACK)
    rig.channel.sigCurrentResultChanged.emit(source)
    rig.widget.startButton.click()
    for key in (QtCore.Qt.Key_2, QtCore.Qt.Key_3, QtCore.Qt.Key_2):
        qtbot.keyClick(rig.widget, key)
    assert rig.pane.moves == [(0, 0), (0, 1), (0, 2), (0, 3)]
    rig.widget.applyButton.click()
    assert [r.name for r in rig.produced] == ["cells – Category 2", "cells – Category 3"]
    first = rig.produced[0]
    np.testing.assert_array_equal(first.data, data[[0, 2]])
    assert first.axis_labels == ["Z", "Y", "X"]
    assert list(first.axis_scales) == [0.5, 0.1, 0.1] and first.scale_unit == "um"
    assert first.coordinate_space_uid == source.coordinate_space_uid
    assert "2 of 5 Z planes not sorted" in rig.widget.summaryLabel.text()
    assert _names(rig.pane) == ["cells"]  # the source is untouched
    np.testing.assert_array_equal(source.data, data)


def test_a_lazy_stack_reads_only_the_chosen_planes():
    class Lazy:
        def __init__(self, array):
            self.array, self.shape, self.dtype, self.ndim = array, array.shape, array.dtype, array.ndim
            self.reads = []

        def __getitem__(self, key):
            self.reads.append(key)
            return self.array[key]

    array = np.arange(6 * 2 * 2).reshape(6, 2, 2)
    lazy = Lazy(array)
    out = planes_result(_result("s", lazy), 0, [4, 1], name="s – B", operation="sorter")
    np.testing.assert_array_equal(out.data, array[[4, 1]])
    assert len(lazy.reads) == 2


def test_screenshot_of_a_started_panel(qapp, qtbot):
    path = os.environ.get("SORTER_SCREENSHOT")
    if not path:
        pytest.skip("set SORTER_SCREENSHOT to write the panel's picture")
    rig = _rig(qapp, [_result(f"cell_{i:02d}", np.zeros((2, 4, 4))) for i in range(80)])
    rig.widget.resize(340, 420)
    rig.widget.startButton.click()
    for key in (QtCore.Qt.Key_Right,) * 8 + (QtCore.Qt.Key_Left,) * 3:
        qtbot.keyClick(rig.widget, key)
    rig.widget.show()
    qtbot.wait(50)
    rig.widget.grab().save(path)


def test_the_viewer_slider_reaches_every_plane_of_a_scaled_axis():
    # napari's dims range is in world units (1.8 for ten planes 0.2 apart);
    # the step must be clamped by the number of planes instead.
    from napari.components import Dims

    dims = Dims(ndim=3, range=((0, 1.8, 0.2), (0, 9, 1), (0, 9, 1)))
    stand_in = SimpleNamespace(napariViewer=SimpleNamespace(dims=dims), _logger=None)
    ReconstructionView.moveDimStep(stand_in, 0, 7)
    assert dims.current_step[0] == 7
    ReconstructionView.moveDimStep(stand_in, 0, 40)
    assert dims.current_step[0] == 9


def test_after_the_last_item_the_pass_waits_for_apply(qapp, qtbot):
    results = [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(2)]
    rig = _rig(qapp, results)
    rig.widget.startButton.click()
    qtbot.keyClick(rig.viewer, QtCore.Qt.Key_Return)  # Enter does nothing yet
    assert rig.controller.session.decisions == [None, None]
    qtbot.keyClick(rig.viewer, QtCore.Qt.Key_Right)
    qtbot.keyClick(rig.viewer, QtCore.Qt.Key_Left)
    assert rig.widget.isAwaitingApply() and rig.widget.applyButton.isDefault()
    assert "All sorted" in rig.widget.itemLabel.text()
    assert _names(rig.pane) == ["r0", "r1"]
    qtbot.keyClick(rig.viewer, QtCore.Qt.Key_Right)  # no more deciding
    assert rig.controller.session.decisions == [1, 0]
    assert rig.viewer.keys == [QtCore.Qt.Key_Return]  # Enter was not taken before the end
    qtbot.keyClick(rig.widget, QtCore.Qt.Key_Backspace)  # change the last one
    assert not rig.widget.isAwaitingApply()
    qtbot.keyClick(rig.widget, QtCore.Qt.Key_Right)
    assert rig.controller.session.decisions == [1, 1]
    qtbot.keyClick(rig.viewer, QtCore.Qt.Key_Enter)
    assert not rig.widget.isRunning() and _names(rig.pane) == ["r0", "r1"]
    assert "Nothing to change" in rig.widget.summaryLabel.text()


def test_keys_follow_the_viewer_floated_into_its_own_window(qapp, qtbot):
    rig = _rig(qapp, [_result("r0", np.zeros((2, 4, 4))), _result("r1", np.zeros((2, 4, 4)))])
    floating = QtWidgets.QWidget(None, QtCore.Qt.Tool)  # a floated dock's window
    qtbot.addWidget(floating)
    rig.viewer.setParent(floating)
    rig.widget.startButton.click()
    qtbot.keyClick(rig.viewer, QtCore.Qt.Key_Right)
    assert rig.controller.session.decisions == [1, None] and rig.viewer.keys == []


def test_an_image_window_of_the_sorted_data_takes_the_keys_typing_does_not(qapp, qtbot):
    from imswitch.improcess.view.image_window import ImageWindow

    stack = _result("stack", np.arange(4 * 4 * 4, dtype=float).reshape(4, 4, 4))
    other = _result("other", np.zeros((4, 4, 4)))
    rig = _rig(qapp, [other, stack])
    mine, theirs = ImageWindow(stack), ImageWindow(other)
    for window in (mine, theirs):
        qtbot.addWidget(window)
    field = QtWidgets.QSpinBox(mine)
    rig.widget.setMode(MODE_STACK)
    rig.widget.startButton.click()
    assert rig.controller.session.count == 4
    qtbot.keyClick(theirs, QtCore.Qt.Key_Right)  # another result's window
    assert rig.controller.session.decisions[0] is None
    field.setFocus()
    qtbot.keyClick(field, QtCore.Qt.Key_2)  # typing into a spin box
    assert rig.controller.session.decisions[0] is None
    qtbot.keyClick(mine, QtCore.Qt.Key_Right)
    assert rig.controller.session.decisions[0] == 1


# -- starring in the Session ---------------------------------------------------


class _SessionStub:
    """What the Sorter asks of the Session panel's controller."""

    def __init__(self, owners, open_=True):
        self.session = object() if open_ else None
        self._owners = owners          # id(result) -> dataset id
        self.starred = []

    def datasetIdForResult(self, result):
        return self._owners.get(id(result))

    def setDatasetsFavorite(self, dataset_ids, favorite=True):
        self.starred.append((list(dataset_ids), favorite))
        return len(dataset_ids)


def test_the_starring_category_is_offered_only_with_a_session_in_results_mode(qapp, qtbot):
    results = [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(2)]
    session = _SessionStub({}, open_=False)
    rig = _rig(qapp, results, sessionController=lambda: session)
    qtbot.addWidget(rig.widget)
    rig.widget.show()
    assert not rig.widget.lastFavoritesCheck.isVisible()
    session.session = object()
    rig.channel.sigCurrentResultChanged.emit(results[0])
    assert rig.widget.lastFavoritesCheck.isVisible()
    rig.widget.lastFavoritesCheck.setChecked(True)
    assert rig.widget.settings()["last_favorites"]
    assert rig.widget.categoryNames()[-1] == "Favorite"
    rig.widget.setMode("stack")
    assert not rig.widget.lastFavoritesCheck.isVisible()
    assert not rig.widget.settings()["last_favorites"]
    assert rig.widget.categoryNames()[-1] != "Favorite"


def test_the_last_category_stars_the_datasets_and_leaves_the_names(qapp, qtbot):
    results = [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(4)]
    # r1 and r2 are two results of one dataset; r3 belongs to none.
    session = _SessionStub({id(results[0]): "a", id(results[1]): "b", id(results[2]): "b"})
    rig = _rig(qapp, results, sessionController=session)
    qtbot.addWidget(rig.widget)
    rig.widget.setCategoryCount(3)                      # Remove / keep / Favorite
    rig.widget.firstRemovesCheck.setChecked(True)
    rig.widget.lastFavoritesCheck.setChecked(True)
    rig.controller.start()
    for category in (0, 2, 2, 2):
        rig.controller.decide(category)
    rig.controller.apply()
    assert session.starred == [(["b"], True)]
    assert _names(rig.pane) == ["r1", "r2", "r3"]        # r0 removed, no label added
    summary = rig.widget.summaryLabel.text()
    assert "Starred 1 dataset" in summary and "1 favorite result" in summary


def test_two_categories_keep_or_star_without_removing(qapp, qtbot):
    results = [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(2)]
    session = _SessionStub({id(results[0]): "a", id(results[1]): "b"})
    rig = _rig(qapp, results, sessionController=session)
    qtbot.addWidget(rig.widget)
    rig.widget.firstRemovesCheck.setChecked(False)
    rig.widget.lastFavoritesCheck.setChecked(True)
    rig.controller.start()
    rig.controller.decide(0)
    rig.controller.decide(1)
    rig.controller.apply()
    assert session.starred == [(["b"], True)]
    assert _names(rig.pane) == ["r0", "r1"]              # one category left: no label


def test_without_the_option_nothing_is_starred(qapp, qtbot):
    results = [_result(f"r{i}", np.zeros((2, 4, 4))) for i in range(2)]
    session = _SessionStub({id(results[0]): "a", id(results[1]): "b"})
    rig = _rig(qapp, results, sessionController=session)
    qtbot.addWidget(rig.widget)
    rig.controller.start()
    rig.controller.decide(1)
    rig.controller.decide(1)
    rig.controller.apply()
    assert session.starred == []


def test_the_session_controller_names_a_results_dataset_and_stars_it():
    from imswitch.improcess.controller.ProcessingSessionController import (
        ProcessingSessionController,
    )

    starred, renders = [], []
    known = {"a": object()}
    session = SimpleNamespace(
        dataset_by_id=known.get,
        set_favorite=lambda ids, favorite: starred.append((list(ids), favorite)),
    )
    loaded, claimed, stranger = object(), SimpleNamespace(_session_dataset_id="a"), object()
    gone = SimpleNamespace(_session_dataset_id="zz")
    controller = SimpleNamespace(
        _session=session, _loadedResultOwners={id(loaded): "a"},
        _render=lambda: renders.append(1),
    )
    idFor = lambda result: ProcessingSessionController.datasetIdForResult(controller, result)  # noqa: E731
    assert idFor(loaded) == "a" and idFor(claimed) == "a"
    assert idFor(stranger) is None and idFor(gone) is None
    assert ProcessingSessionController.setDatasetsFavorite(controller, ["a", "a", ""]) == 1
    assert starred == [(["a"], True)] and renders == [1]
    controller._session = None
    assert idFor(loaded) is None
    assert ProcessingSessionController.setDatasetsFavorite(controller, ["a"]) == 0
