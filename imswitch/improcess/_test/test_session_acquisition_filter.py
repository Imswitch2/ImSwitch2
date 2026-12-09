"""The Session acquisition filter is derived from catalog metadata only."""

import pytest

from imswitch.improcess.model.processing_session import SessionDataset


@pytest.mark.parametrize("kind, spatial, count, tag, label", [
    ("scan", "XY", None, "XY", "XY (2D)"),
    ("scan", "XYZ", None, "XYZ", "XYZ (3D)"),
    ("scan", "XZ", None, "XZ", "XZ"),
    ("scan", "Z", None, "Z", "Z"),
    ("time-lapse", "2D", 5, "XYT", "XYT (2D)"),
    ("time-lapse", "YZ", 5, "YZT", "YZT"),
    ("time-lapse", "3D", 5, "XYZT", "XYZT (3D)"),
    ("time-lapse", "", 5, "T", "T"),
    ("time-lapse", "XY", 1, "XY", "XY (2D)"),
    ("tiling", "", None, "tiling", "Tiling"),
    ("tiling", "XY", None, "tiling", "Tiling"),
    ("tiling-timelapse", "", None, "tiling-timelapse", "Tiled timelapse"),
    ("tiling-timelapse", "XYZ", 5, "tiling-timelapse", "Tiled timelapse"),
    ("scan", "", None, "other", "Other"),
    ("scan", "unknown", None, "other", "Other"),
])
def test_catalog_acquisition_type(kind, spatial, count, tag, label):
    dataset = SessionDataset("id", "recording", kind, "/missing/file", None,
                             scan_label=spatial, planned_timepoints=count)
    dimension = dataset.dimension_tag
    assert dataset.acquisition_filter_tag == tag
    assert dataset.acquisition_filter_label == label
    dataset.raw_deleted = True
    assert dataset.acquisition_filter_tag == tag
    assert dataset.dimension_tag == dimension
    assert "acquisition_filter_tag" not in vars(dataset)


def test_filter_options_and_row_membership(qtbot):
    from qtpy import QtCore
    from imswitch.improcess.view.ProcessingSessionFrame import ProcessingSessionFrame

    frame = ProcessingSessionFrame()
    qtbot.addWidget(frame)
    frame.setSessionActive(True, "acquisition filter")

    def entry(name, kind, spatial="", count=None):
        ds = SessionDataset(name, name, kind, "/missing/file", None,
                            scan_label=spatial, planned_timepoints=count)
        return {"id": name, "label": name, "search": name, "state": "raw",
                "acquisition_type": ds.acquisition_filter_tag,
                "acquisition_type_label": ds.acquisition_filter_label}

    entries = [entry("xy", "scan", "XY"), entry("timed", "time-lapse", "XY", 3),
               entry("mosaic", "tiling"), entry("series", "tiling-timelapse"),
               entry("unknown", "scan")]
    frame.setDatasets(entries)
    combo = frame.dimensionFilterCombo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "All", "XY (2D)", "XYT (2D)", "Tiling", "Tiled timelapse", "Other"]

    def visible():
        return {frame.datasetList.topLevelItem(i).data(0, QtCore.Qt.UserRole)
                for i in range(frame.datasetList.topLevelItemCount())}

    for tag, name in [("tiling", "mosaic"), ("tiling-timelapse", "series"),
                      ("other", "unknown"), ("XY", "xy"), ("XYT", "timed")]:
        combo.setCurrentIndex(combo.findData(tag))
        assert visible() == {name}
    combo.setCurrentIndex(combo.findData("tiling"))
    frame.setDatasets([entries[0]])
    assert combo.currentData() == "tiling"
    assert not visible()
    frame.setDatasets(entries)
    assert visible() == {"mosaic"}
    # A row that changes category must enter/leave the filtered view immediately.
    frame.updateDataset(entry("mosaic", "tiling-timelapse"))
    assert not visible()
    frame.updateDataset(entry("unknown", "tiling"))
    assert visible() == {"unknown"}
    combo.setCurrentIndex(combo.findData("all"))
    assert visible() == {"xy", "timed", "mosaic", "series", "unknown"}
