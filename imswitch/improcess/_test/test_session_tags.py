"""``#tag`` words in the session notes filter the Session list across subfolders."""

from pathlib import Path

import h5py
import numpy as np
import pytest

from imswitch.imcommon.model.tags import (
    extract_tags, matches_tags, split_query, tags_from_attrs,
)


def test_tags_are_hash_words_at_a_word_boundary():
    text = "HeLa #Mitochondria, #cells/hela. C# http://x/#frag #mito-2 #a_b #mitochondria"
    assert extract_tags(text) == ("mitochondria", "cells/hela", "mito-2", "a_b")
    assert extract_tags(None) == () and extract_tags("no tags") == ()


def test_tags_are_read_from_every_notes_entry_only():
    attrs = {"notes:session": "dish 3 #mito", "notes:operator": "#lenny",
             "laser:name": "#not-a-note", "grp/notes:session": "#nested"}
    assert tags_from_attrs(attrs) == ("mito", "lenny", "nested")


def test_a_wanted_tag_matches_nested_and_partial_tags():
    assert matches_tags(("cells/hela",), ["cells"])
    assert matches_tags(("mitochondria",), ["#MITO"])
    assert not matches_tags(("er",), ["mito"])
    assert not matches_tags(("mito",), ["mito", "er"])
    assert matches_tags((), [])


def test_the_filter_box_splits_into_tags_and_text():
    assert split_query("#mito foo #Cells") == (("mito", "cells"), "foo")
    assert split_query("# foo") == ((), "# foo")


def _write(path, note):
    with h5py.File(path, "w") as f:
        ds = f.create_dataset("Camera", data=np.zeros((1, 4, 4), dtype=np.uint16))
        ds.attrs["notes:session"] = note


def test_discovery_reads_tags_from_recordings_in_subfolders(tmp_path):
    from imswitch.improcess.model.processing_session import ProcessingSession

    (tmp_path / "day1").mkdir()
    _write(tmp_path / "day1" / "a.hdf5", "dish 1 #mitochondria")
    _write(tmp_path / "b.hdf5", "plain")
    scan_label, decoded, tags = ProcessingSession._source_info(tmp_path / "day1" / "a.hdf5", "Camera")
    assert tags == ("mitochondria",)
    assert ProcessingSession._source_info(tmp_path / "b.hdf5", "Camera")[2] == ()


@pytest.fixture
def frame(qtbot):
    from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame

    frame = ProcessingSessionFrame()
    qtbot.addWidget(frame)
    frame.setSessionActive(True, "tags")
    return frame


def _entry(name, tags=(), folder=""):
    return {"id": name, "label": name, "search": name, "state": "raw",
            "tags": tuple(tags), "folder": folder}


def _labels(frame):
    return [frame.datasetList.topLevelItem(i).text(1)
            for i in range(frame.datasetList.topLevelItemCount())]


def test_a_tag_in_the_filter_box_selects_by_tag_and_tells_the_controller(frame, qtbot):
    frame.setDatasets([_entry("a", ["mito"], "day1"), _entry("b", ["er"], "day2")])
    with qtbot.waitSignal(frame.sigTagFilterChanged) as blocker:
        frame.datasetSearchEdit.setText("#mito")
    assert blocker.args == [("mito",)]
    assert _labels(frame) == ["day1/a"]
    with qtbot.waitSignal(frame.sigTagFilterChanged) as blocker:
        frame.datasetSearchEdit.setText("")
    assert blocker.args == [()]
    assert sorted(_labels(frame)) == ["a", "b"]


def test_plain_text_does_not_start_a_tag_search(frame, qtbot):
    frame.setDatasets([_entry("a"), _entry("b")])
    with qtbot.assertNotEmitted(frame.sigTagFilterChanged):
        frame.datasetSearchEdit.setText("a")


def test_the_tag_menu_lists_tags_and_toggles_the_filter(frame):
    frame.setKnownTags({"mito": 2, "er": 1})
    texts = [a.text() for a in frame.tagMenu.actions()]
    assert texts == ["#er  (1)", "#mito  (2)"]
    frame.tagMenu.actions()[1].trigger()
    assert frame.datasetSearchEdit.text() == "#mito"
    frame.tagMenu.actions()[1].trigger()
    assert frame.datasetSearchEdit.text() == ""


def test_a_session_finds_tagged_recordings_in_every_subfolder_and_keeps_tags_on_save(tmp_path):
    from imswitch.improcess.model.processing_session import ProcessingSession

    raw = tmp_path / "raw"
    (raw / "day1" / "dish2").mkdir(parents=True)
    (raw / "day2").mkdir()
    _write(raw / "day1" / "dish2" / "a.hdf5", "#Mitochondria after drug")
    _write(raw / "day2" / "b.hdf5", "#er only")
    _write(raw / "c.hdf5", "no tag")
    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    tagged = {Path(d.primary_path).name: d.tags for d in session.datasets}
    assert tagged == {"a.hdf5": ("mitochondria",), "b.hdf5": ("er",), "c.hdf5": ()}
    found = [Path(d.primary_path).name for d in session.datasets
             if matches_tags(d.tags, ["mito"])]
    assert found == ["a.hdf5"]


def test_the_controller_lists_matching_recordings_of_all_folders(tmp_path):
    from types import MethodType, SimpleNamespace

    from imswitch.improcess.controller.ProcessingSessionController import (
        ProcessingSessionController as Cls,
    )
    from imswitch.improcess.model.processing_session import ProcessingSession

    raw = tmp_path / "raw"
    (raw / "day1").mkdir(parents=True)
    _write(raw / "day1" / "a.hdf5", "#mito")
    _write(raw / "b.hdf5", "#er")
    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()

    shown = []
    widget = SimpleNamespace(
        setDatasets=lambda e: shown.append([x["label"] for x in e]),
        setKnownTags=lambda c: shown.append(dict(c)),
        setFolderNavigation=lambda *a: None,
        currentDatasetId=lambda: None)
    ctrl = SimpleNamespace(
        _session=session, _browseDirectory=raw, _tagFilter=(), _widget=widget,
        _selectedDatasetId=None, _selectedReconKey=None, _stagedHdf5Paths=set(),
        _queue_states=lambda: {}, _renderSelected=lambda: None)
    for name in ("_render", "setTagFilter", "_dataset_folder_label"):
        setattr(ctrl, name, MethodType(getattr(Cls, name), ctrl))
    ctrl._dataset_entry = lambda ds, queue_state=None: {
        "id": ds.id, "label": Path(ds.primary_path).name,
        "folder": Cls._dataset_folder_label(ctrl, ds)}
    ctrl._render()
    assert shown[-2] == {"mito": 1, "er": 1} and shown[-1] == ["b.hdf5"]
    ctrl.setTagFilter(("mito",))
    assert shown[-1] == ["a.hdf5"]
    ctrl.setTagFilter(())
    assert shown[-1] == ["b.hdf5"]


def test_an_ome_tiff_note_is_read_back_as_the_session_note(tmp_path):
    import tifffile

    from imswitch.improcess.model.processing_session import ProcessingSession

    path = tmp_path / "a.ome.tiff"
    tifffile.imwrite(path, np.zeros((4, 4), np.uint16), ome=True,
                     metadata={"axes": "YX", "Description": "dish 2 #Mitochondria"})
    assert ProcessingSession._source_info(path, None)[2] == ("mitochondria",)
    plain = tmp_path / "b.ome.tiff"
    tifffile.imwrite(plain, np.zeros((4, 4), np.uint16), ome=True,
                     metadata={"axes": "YX", "Description": '{"color": "#ff0000"}'})
    assert ProcessingSession._source_info(plain, None)[2] == ()
