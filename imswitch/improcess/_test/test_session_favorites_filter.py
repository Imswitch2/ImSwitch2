"""The Session favorites filter shows that it is on and explains an empty list."""

import pytest


@pytest.fixture
def frame(qtbot):
    from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame

    frame = ProcessingSessionFrame()
    qtbot.addWidget(frame)
    frame.setSessionActive(True, "favorites filter")
    return frame


def _entry(name, favorite=False, state="raw"):
    return {"id": name, "label": name, "search": name, "state": state,
            "favorite": favorite}


def _rows(frame):
    from qtpy import QtCore

    return [frame.datasetList.topLevelItem(i).data(0, QtCore.Qt.UserRole)
            for i in range(frame.datasetList.topLevelItemCount())]


def test_the_favorites_button_looks_different_when_it_is_on(frame):
    button = frame.favoriteOnlyBtn
    assert button.text() == "☆"
    assert button.toolTip() == "Show favorites only"
    button.setChecked(True)
    assert button.text() == "★"
    assert "show all datasets" in button.toolTip()
    assert ":checked" in button.styleSheet()
    button.setChecked(False)
    assert button.text() == "☆"
    assert button.toolTip() == "Show favorites only"


def test_favorites_only_without_favorites_says_how_to_add_one(frame):
    frame.setDatasets([_entry("a"), _entry("b")])
    assert frame.datasetList.emptyMessage() == ""
    frame.favoriteOnlyBtn.setChecked(True)
    assert _rows(frame) == []
    message = frame.datasetList.emptyMessage()
    assert message.startswith("No favorites in this folder yet.")
    assert "☆" in message and "★" in message
    frame.favoriteOnlyBtn.setChecked(False)
    assert frame.datasetList.emptyMessage() == ""
    assert sorted(_rows(frame)) == ["a", "b"]


def test_the_message_goes_when_a_favorite_arrives(frame):
    frame.setDatasets([_entry("a"), _entry("b")])
    frame.favoriteOnlyBtn.setChecked(True)
    assert frame.datasetList.emptyMessage()
    frame.setDatasets([_entry("a", favorite=True), _entry("b")])
    assert _rows(frame) == ["a"]
    assert frame.datasetList.emptyMessage() == ""


def test_favorites_hidden_by_another_filter_are_not_called_missing(frame):
    frame.setDatasets([_entry("a", favorite=True), _entry("b")])
    frame.favoriteOnlyBtn.setChecked(True)
    frame.datasetSearchEdit.setText("b")
    assert _rows(frame) == []
    assert frame.datasetList.emptyMessage() == "No favorites match the other filters."


def test_filters_that_hide_every_dataset_say_so(frame):
    frame.setDatasets([_entry("a"), _entry("b")])
    frame.datasetSearchEdit.setText("zzz")
    assert _rows(frame) == []
    assert frame.datasetList.emptyMessage() == "No datasets match the filters."


def test_a_folder_without_datasets_shows_no_filter_message(frame):
    frame.setDatasets([])
    frame.favoriteOnlyBtn.setChecked(True)
    assert frame.datasetList.emptyMessage() == ""


def test_the_empty_message_paints_without_error(frame, qtbot):
    frame.setDatasets([_entry("a")])
    frame.favoriteOnlyBtn.setChecked(True)
    frame.resize(520, 420)
    frame.show()
    qtbot.waitExposed(frame)
    assert not frame.grab().isNull()
