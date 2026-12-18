"""The Metadata panel's Summary: what the model makes of real files.

Recordings are written by the production storers with the attributes the mock
setup publishes (see ``_summary_recordings``); processed results are made by
running workflows on them, in memory and saved in every format.
"""

import json
import math
import os

import h5py
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess._test import _summary_recordings as R  # noqa: E402
from imswitch.improcess._test._summary_recordings import (  # noqa: E402
    camera_recording,
    laser_keys,
    record,
    scan_attrs,
    scan_recording,
)
from imswitch.improcess.model import metadata_summary as ms  # noqa: E402
from imswitch.improcess.model.metadata_summary import (  # noqa: E402
    NOT_RECORDED,
    laser_wavelength,
    summarise,
    summary_to_text,
)
from imswitch.improcess.model.metadata_tree import metadata_tree_from_result, read_metadata_tree  # noqa: E402


@pytest.fixture(scope="module")
def registry():
    from imswitch.improcess.workflows import bootstrap_registry

    return bootstrap_registry(user_plugins=False)


@pytest.fixture(scope="module")
def scan_file(tmp_path_factory):
    return scan_recording(tmp_path_factory.mktemp("scan") / "rec.hdf5")


def _card(container, title):
    cards = container.cards
    found = [card for card in cards if card.title == title]
    assert found, (title, [card.title for card in cards])
    return found[0]


def _field(card, label):
    return dict((name, cell) for name, cell in card.fields)[label]


def _table(card, first_column):
    return next(table for table in card.tables if table.columns[0] == first_column)


def _rows(table):
    return {row[0].text: dict(zip(table.columns, row)) for row in table.rows}


def _only_section(summary):
    assert len(summary.sections) == 1
    return summary.sections[0]


def _assert_accounted(section):
    """Every key is either used by a card or listed under Other -- exactly."""
    keys = set(section.keys)
    assert set(section.consumed) | set(section.other) == keys
    assert not set(section.consumed) & set(section.other)
    if section.other:
        other = next(card for card in section.cards if card.icon == "other")
        assert [row[0].text for row in other.tables[0].rows] == list(section.other)


# -- a scan recording ------------------------------------------------------------------

def test_a_scan_recording_reads_card_by_card(scan_file):
    summary = summarise(read_metadata_tree(scan_file))
    assert summary is not None and summary.reader == "imswitch-recording"
    section = _only_section(summary)
    titles = [card.title for card in section.cards]
    assert titles == ["Acquisition", "Image", "Scan", "Lasers", "Detectors", "Stage and positioners",
                      "Recording", "Other"]

    acquisition = _card(section, "Acquisition")
    assert _field(acquisition, "Measurement").text == "Advanced scan"
    recorded = _field(acquisition, "Recorded")
    assert recorded.text == "2026-11-30 14:22 UTC"                 # compact; the full value in the tooltip
    assert "2026-11-30T14:22:05+00:00" in recorded.tooltip
    assert _field(acquisition, "ImSwitch version").text == "2.9.0"
    assert _field(acquisition, "Detector").text == "APD"
    assert _field(acquisition, "Shape and dtype").text == "4 × 15 × 20  uint16"
    outcome = _field(acquisition, "Outcome")
    assert outcome.text == "complete (4 of 4 frames)" and outcome.status == "ok"
    assert _field(acquisition, "Session notes").text == "beads, slide 3"
    # The raw key behind a value, and where it sits in the file.
    assert outcome.keys[0] == "recording:completion_outcome"
    assert outcome.paths[0] == "APD/data/recording:completion_outcome"
    assert _field(acquisition, "Session notes").paths == ("APD/metadata/notes/session",)

    image = _card(section, "Image")
    axes_table = _table(image, "Axis")
    assert [row[0].text for row in axes_table.rows] == ["T", "Y", "X"]      # a row for every axis
    pixels = _rows(axes_table)
    assert pixels["X"]["Pixel size"].text == "0.1 µm" and pixels["X"]["Extent"].text == "2 µm"
    assert pixels["Y"]["Pixels"].text == "15" and pixels["T"]["Pixel size"].text == "—"
    assert _field(image, "Field of view").text == "2 × 1.5 µm (x × y)"

    scan = _card(section, "Scan")
    axes = _rows(_table(scan, "Role"))
    assert set(axes) == {"fast", "slow"}
    assert axes["fast"]["Device"].text == "X" and axes["slow"]["Device"].text == "Y"
    assert axes["fast"]["Step"].text == "0.1 µm"          # unit from the recorded layout
    assert axes["fast"]["Length"].text == "2 µm" and axes["fast"]["Pixels"].text == "20"
    assert axes["slow"]["Pixels"].text == "15" and not axes["slow"]["Device"].secondary   # positive: not marked
    assert "Direction" not in _table(scan, "Role").columns
    assert _field(scan, "Scan panel").text == "Advanced scan"
    # Times in the unit the scan panels write them in (s, phase delay µs), readable.
    assert _field(scan, "Pixel dwell").text == "20 µs"
    assert _field(scan, "TTL sequence time").text == "1 ms"
    assert _field(scan, "Phase delay").text == "0 s"
    assert "Seconds" in _field(scan, "Pixel dwell").tooltip
    assert _field(scan, "Timing").text.startswith("policy advanced-compatible-v1, grid 10 µs")
    ttl = _rows(_table(scan, "TTL line"))
    assert set(ttl) == {"405 (ON)", "488 (EXC)", "561 (EXC)"}
    assert ttl["488 (EXC)"]["Line step power"].text == "100%"
    assert scan.raster["fast"][1:] == (2.0, 20) and scan.raster["slow"][1:] == (1.5, 15)

    lasers = _card(section, "Lasers")
    table = _table(lasers, "Laser")
    assert table.columns == ["Laser", "On", "Live power", "Scan power", "Control"]
    # One range for every laser: said once, not repeated down a column.
    power_range = _field(lasers, "Power range")
    assert power_range.text == "0 – 100 mW" and "Laser:561 (EXC):RangeMax" in power_range.keys
    rows = _rows(table)
    assert rows["405 (ON)"]["Live power"].text == "12.5 mW"
    assert rows["405 (ON)"]["Scan power"].text == "30 mW"
    follows = rows["488 (EXC)"]["Scan power"]
    assert follows.text == "31 mW" and follows.secondary == "follows Live"
    assert follows.full_text == "31 mW (follows Live)"
    assert rows["405 (ON)"]["Scan power"].secondary == ""
    assert rows["561 (EXC)"]["On"].text == "off"
    assert rows["405 (ON)"]["Control"].text == "ao"
    assert rows["488 (EXC)"]["Laser"].wavelength_nm == 488
    assert "Laser:488 (EXC):Units" in rows["488 (EXC)"]["Live power"].keys

    detectors = _rows(_table(_card(section, "Detectors"), "Detector"))
    assert detectors["APD"]["Model"].text == "APD" and detectors["APD"]["ROI"].text == "0, 0 · 100 × 100"
    assert detectors["APD"]["Pixel size"].text == "1 µm"          # [z, y, x] µm, z the placeholder 1
    stage = _rows(_table(_card(section, "Stage and positioners"), "Positioner"))
    assert stage["Z"]["Position"].text == "1.5"
    assert "No unit is recorded" in stage["Z"]["Position"].tooltip
    recording = _card(section, "Recording")
    assert _field(recording, "Frames").text == "4 planned, 4 written"
    assert _field(recording, "File format").text == "HDF5"
    assert _field(recording, "Time (Recording panel)").text == "not set"
    _assert_accounted(section)
    # Uninterpreted keys are listed, nothing hidden.
    assert "ScanTTL:advanced_mode" in section.other


def test_the_dwell_that_played_is_shown_beside_the_one_asked_for():
    attrs = ms.Attrs()
    for key, value in {"ScanStage:sequence_time": 1.5e-5, "ScanStage:dwell_time": 2e-5,
                       "ScanStage:d3step_delay": 2000, "ScanStage:axis_length": [2.0, 1.0],
                       "ScanStage:axis_step_size": [0.1, 0.1]}.items():
        attrs.add(key, value, f"d/{key}")
    section = ms.ImSwitchRecordingReader().section(ms.RecordingContext(attrs=attrs))
    scan = _card(section, "Scan")
    dwell = _field(scan, "Pixel dwell")
    assert dwell.text == "20 µs" and dwell.secondary == "asked 15 µs"
    assert dwell.keys[:2] == ("ScanStage:dwell_time", "ScanStage:sequence_time")
    assert _field(scan, "Slice pause").text == "2 ms"
    _assert_accounted(section)


# -- a camera recording -----------------------------------------------------------------

@pytest.mark.parametrize("fmt", ["hdf5", "zarr"])
def test_a_camera_recording_stopped_early_with_an_assumed_pixel_size(tmp_path, fmt):
    path = camera_recording(tmp_path / f"cam.{fmt}", fmt=fmt, frames=5, written=3)
    section = _only_section(summarise(read_metadata_tree(path)))
    outcome = _field(_card(section, "Acquisition"), "Outcome")
    assert outcome.text == "stopped early after 3 of 5 frames" and outcome.status == "warn"
    assert not any(card.title == "Scan" for card in section.cards)
    pixel = _rows(_table(_card(section, "Image"), "Axis"))["X"]["Pixel size"]
    assert pixel.text == "6.5 µm" and pixel.secondary == "assumed" and pixel.status == "warn"
    assert "Detector:Camera:Param:Camera pixel size source" in pixel.keys
    detector = _rows(_table(_card(section, "Detectors"), "Detector"))["Camera"]
    assert detector["Pixel size"].full_text == "6.5 µm (assumed)" and detector["Pixel size"].status == "warn"
    assert detector["ROI"].text == "0, 0 · 2048 × 2048"
    assert sorted(detector["Exposure"].text.split("; ")) == ["Real exposure time 0.0100013",
                                                            "Set exposure time 0.01"]
    assert "Trigger source Internal trigger" in detector["Other parameters"].text
    lasers = _table(_card(section, "Lasers"), "Laser")
    assert "Scan power" not in lasers.columns            # an older file: fewer columns
    # No scan keys: no scan claimed.
    assert _field(_card(section, "Acquisition"), "Measurement").text == "Recording"
    _assert_accounted(section)


def test_a_snapshot_says_so(tmp_path):
    attrs = {"Detector:Camera:Model": "cam", "Rec:Mode": "Snap"}
    path = record(tmp_path / "snap.hdf5", {"Camera": attrs}, frames=1, shape=(8, 8))
    section = _only_section(summarise(read_metadata_tree(path)))
    assert _field(_card(section, "Acquisition"), "Measurement").text == "Snapshot"


def test_a_time_lapse_says_which_timepoint(tmp_path):
    attrs = {**R.camera_attrs(), "recording:num_timepoints": 5, "recording:lapse_index": 1,
             "recording:lapse_interval_s": 30.0}
    path = record(tmp_path / "lapse.hdf5", {"Camera": attrs}, frames=3, shape=(8, 8))
    section = _only_section(summarise(read_metadata_tree(path)))
    kind = _field(_card(section, "Acquisition"), "Measurement")
    assert kind.text == "Time lapse (timepoint 2 of 5)"
    assert "recording:num_timepoints" in kind.keys
    recording = _card(section, "Recording")
    assert _field(recording, "Time lapse").text == "timepoint 2 of 5"
    assert _field(recording, "Lapse interval").text == "30 s"


# -- lasers ------------------------------------------------------------------------------

def test_lasers_with_and_without_the_newer_keys(tmp_path):
    attrs = {**laser_keys(("488",), scan_power=True), **laser_keys(("640",), scan_power=False, units=None)}
    del attrs["Laser:640:Value"]
    path = record(tmp_path / "l.hdf5", {"Camera": {**attrs, "Detector:Camera:Model": "cam"}}, shape=(4, 4))
    rows = _rows(_table(_card(_only_section(summarise(read_metadata_tree(path))), "Lasers"), "Laser"))
    assert rows["488"]["Live power"].text == "12.5 mW"
    assert rows["640"]["Live power"].text == NOT_RECORDED and rows["640"]["Live power"].missing
    assert rows["640"]["Scan power"].text == NOT_RECORDED
    assert rows["640"]["Range"].missing


@pytest.mark.parametrize("name,expected", [
    ("488", 488), ("640nm", 640), ("488 (EXC)", 488), ("405 nm (ON)", 405), ("Cobolt 561 nm", 561),
    ("laser-775nm", 775),
    ("Laser 2", None), ("405on", None), ("MPB 2W", None), ("488nm and 561nm", None), ("12", None),
    ("UV", None), ("9999", None), ("", None),
])
def test_wavelengths_are_read_from_a_name_only_when_unambiguous(name, expected):
    nm, note = laser_wavelength(name)
    assert nm == expected
    assert ("read from the laser's name" in note) == (expected is not None)


def test_a_recorded_wavelength_wins_over_the_name():
    assert laser_wavelength("488", 491.5) == (491.5, "Wavelength as recorded.")


# -- several detectors -------------------------------------------------------------------

@pytest.mark.parametrize("fmt", ["hdf5", "zarr"])
def test_a_multi_detector_file_gets_one_section_per_detector(tmp_path, fmt):
    path = record(tmp_path / f"multi.{fmt}", {"APD": scan_attrs("APD"), "APD 2": scan_attrs("APD 2")},
                  fmt=fmt, single_file=True)
    tree = read_metadata_tree(path)
    summary = summarise(tree)
    assert [section.label for section in summary.sections] == ["APD", "APD 2"]
    assert summary.selector_label == "Detector" and summary.default_section == 0
    assert summarise(tree, dataset="APD 2").default_section == 1
    second = summary.sections[1]
    assert _field(_card(second, "Acquisition"), "Detector").text == "APD 2"
    for section in summary.sections:
        _assert_accounted(section)


# -- processed results -----------------------------------------------------------------

def _pipeline(source, fmt, *, out_dir, registry, extra=()):
    from imswitch.improcess.workflows import Process, Reconstruct, Save, Source, Workflow, run

    last = extra[-1].id if extra else "blur"
    workflow = Workflow("w", [
        Source("raw", path=str(source)),
        Reconstruct("view", "view-only", inputs=["raw"]),
        Process("blur", "filter", {"method": "gaussian", "radius": 1.0}, inputs=["view"]),
        *extra,
        Save("out", input=last, fmt=fmt),
    ])
    with run(workflow, registry=registry, out_dir=out_dir) as report:
        return report.result(last), report.receipts[0]


def _assert_result_summary(summary, source_name="rec.hdf5"):
    assert summary.reader == "improcess-result"
    processing = _card(summary, "Processing")
    steps = _table(processing, "#")
    assert [row[1].text for row in steps.rows][-2:] == ["View only", "Filter"]
    assert steps.rows[-1][2].text == "method gaussian, radius 1, amount 0.6"
    made_from = _field(processing, "Made from")
    assert made_from.text == f"from {source_name} (APD) — metadata verified" and made_from.status == "ok"
    section = summary.sections[summary.default_section]
    assert section.heading == f"Original recording: {source_name} (APD)"
    # The original's cards; the Image card is the result's own, not repeated.
    titles = [card.title for card in section.cards]
    assert "Image" not in titles and titles[:3] == ["Acquisition", "Scan", "Lasers"]
    assert _field(_card(section, "Acquisition"), "Outcome").text == "complete (4 of 4 frames)"
    _assert_accounted(section)
    # The result's own cards first: what it is, then how it was made.
    assert [card.title for card in summary.cards][:2] == ["Image", "Processing"]


def test_a_processed_result_in_memory(registry, scan_file, tmp_path):
    result, _receipt = _pipeline(scan_file, "hdf5", out_dir=tmp_path, registry=registry)
    tree = metadata_tree_from_result(result)
    summary = summarise(tree)
    _assert_result_summary(summary)
    image = _card(summary, "Image")
    assert _field(image, "Shape and dtype").text.endswith("float32")      # the result itself
    assert _rows(_table(image, "Axis"))["X"]["Pixel size"].text == "0.1 µm"
    # An original value points under Provenance -> Recording metadata.
    lasers = _rows(_table(_card(summary.sections[0], "Lasers"), "Laser"))
    path = lasers["405 (ON)"]["Live power"].paths[0]
    assert path.startswith("/provenance/recording_metadata/") and path.endswith("/attrs/Laser:405 (ON):Value")
    assert tree.find(path) is not None
    assert set(summary.consumed) | set(summary.other) == set(summary.keys)


@pytest.mark.parametrize("fmt", ["hdf5", "zarr", "tiff", "csv"])
def test_a_saved_result_opened_as_a_file(registry, scan_file, tmp_path, fmt):
    from imswitch.improcess.model.provenance_io import read_provenance
    from imswitch.improcess.workflows import Process

    extra = (Process("mean", "python", {"code": "out = float(data.mean())"}, inputs=["blur"]),) if fmt == "csv" else ()
    _result, receipt = _pipeline(scan_file, fmt, out_dir=tmp_path / "out", registry=registry, extra=extra)
    tree = read_metadata_tree(receipt.primary)
    if fmt == "csv":
        assert summarise(tree) is None                          # the table itself carries nothing
        summary = summarise(tree, document=read_provenance(receipt.primary))
        processing = _card(summary, "Processing")
        assert _field(processing, "Made from").text.endswith("metadata verified")
        assert summary.sections and summary.sections[0].heading == "Original recording: rec.hdf5 (APD)"
        return
    summary = summarise(tree)
    _assert_result_summary(summary)
    shape = _field(_card(summary, "Image"), "Shape and dtype").text
    assert "float32" in shape
    lasers = _rows(_table(_card(summary.sections[0], "Lasers"), "Laser"))
    path = lasers["405 (ON)"]["Live power"].paths[0]
    assert "graph/nodes/" in path and tree.find(path) is not None


def test_a_result_made_from_two_recordings(registry, tmp_path):
    from imswitch.improcess.workflows import Process, Reconstruct, Save, Source, Workflow, run

    first = scan_recording(tmp_path / "a.hdf5")
    second = camera_recording(tmp_path / "b.hdf5", frames=4)
    workflow = Workflow("w", [
        Source("a", path=str(first)), Source("b", path=str(second)),
        Reconstruct("ra", "view-only", inputs=["a"]), Reconstruct("rb", "view-only", inputs=["b"]),
        Process("merge", "python", {"code": "out = data"}, inputs=["ra", "rb"]),
        Save("out", input="merge", fmt="hdf5"),
    ])
    with run(workflow, registry=registry, out_dir=tmp_path / "out") as report:
        saved = report.receipts[0].primary
    summary = summarise(read_metadata_tree(saved))
    assert summary.selector_label == "Recording"
    assert sorted(section.heading for section in summary.sections) == [
        "Original recording: a.hdf5 (APD)", "Original recording: b.hdf5 (Camera)"]
    made_from = [cell.text for label, cell in _card(summary, "Processing").fields if label == "Made from"]
    assert len(made_from) == 2


def test_a_result_of_a_saved_result_opens_on_the_original(registry, scan_file, tmp_path):
    _first, receipt = _pipeline(scan_file, "hdf5", out_dir=tmp_path / "one", registry=registry)
    again, _receipt2 = _pipeline(receipt.primary, "hdf5", out_dir=tmp_path / "two", registry=registry)
    summary = summarise(metadata_tree_from_result(again))
    headings = [section.heading for section in summary.sections]
    assert len(headings) == 2
    # The saved file in between is listed too, but the original is shown.
    chosen = summary.sections[summary.default_section]
    assert chosen.heading == "Original recording: rec.hdf5 (APD)"
    assert ms.default_source_index([{"via": []}, {"via": ["x.h5"]}, {"via": []}]) == 1
    assert any("via" in cell.text for label, cell in _card(summary, "Processing").fields)


# -- old, foreign and malformed --------------------------------------------------------

def test_an_old_file_shows_less_and_says_not_recorded(tmp_path):
    path = tmp_path / "old.hdf5"
    with h5py.File(path, "w") as handle:
        handle.create_dataset("Camera", data=np.zeros((3, 8, 8), np.uint16))
        handle.attrs.update({"Detector:Camera:Model": "ORCA", "Laser:488:Value": 10, "Rec:Mode": "SpecFrames"})
    section = _only_section(summarise(read_metadata_tree(path)))
    acquisition = _card(section, "Acquisition")
    for label in ("Recorded", "ImSwitch version", "Outcome"):
        assert _field(acquisition, label).text == NOT_RECORDED and _field(acquisition, label).missing
    assert not any(card.title == "Scan" for card in section.cards)
    lasers = _table(_card(section, "Lasers"), "Laser")
    assert lasers.columns == ["Laser", "Live power"] and lasers.rows[0][1].text == "10"   # no unit invented
    _assert_accounted(section)


def test_foreign_files_are_not_recognised(tmp_path):
    import tifffile

    foreign = tmp_path / "foreign.h5"
    with h5py.File(foreign, "w") as handle:
        handle.attrs["instrument"] = "someone else's"
        group = handle.create_group("Camera")
        group.create_dataset("data", data=np.zeros((2, 3, 4), np.uint16))
        group.create_group("metadata").create_group("lasers").attrs["488 Laser"] = 12.5
    tiff = tmp_path / "foreign.tif"
    tifffile.imwrite(tiff, np.zeros((4, 5), np.uint16), description="plain image")
    assert summarise(read_metadata_tree(foreign)) is None
    assert summarise(read_metadata_tree(tiff)) is None
    assert summarise(None) is None


BAD_VALUES = [
    ("ScanStage:axis_length", "twenty"), ("ScanStage:axis_length", np.array([])),
    ("ScanStage:axis_step_size", [0, 0, 0]), ("ScanStage:axis_step_size", [float("nan")] * 3),
    ("ScanStage:positive_direction", "yes"), ("ScanStage:scan_dim_target_device", 7),
    ("AcquisitionLayout:json", "{not json"), ("AcquisitionLayout:json", np.array([1, 2])),
    ("Laser:405 (ON):Value", "bright"), ("Laser:405 (ON):Units", 5), ("Laser:405 (ON):Enabled", "maybe"),
    ("Laser:405 (ON):RangeMax", None), ("Laser:405 (ON):Calibration", "{]"),
    ("Detector:APD:ROI", [1, 2]), ("Detector:APD:Pixel size", "small"),
    ("Positioner:X:X:Position", "here"), ("ScanStage:scan_schedule", "__imswitch_json__:[1, 2"),
    ("ScanTTL:linestep_enable", {"405 (ON)": "x"}), ("ScanTTL:target_device", np.array([], dtype=float)),
    ("recording:planned_frames", "many"), ("recording:actual_frames", float("nan")),
    ("acquisition:start_time", "yesterday"), ("acquisition:start_time", 12), ("element_size_um", "x"),
    ("axes", 3), ("recording:completion_outcome", b"\xff\xfe"), ("recording:num_timepoints", -1),
    ("notes:session", np.array([1.0, np.nan])),
]


@pytest.mark.parametrize("key,value", BAD_VALUES)
def test_malformed_values_never_raise(key, value):
    attrs = ms.Attrs()
    for name, good in {**scan_attrs("APD"), "recording:planned_frames": 4, "recording:actual_frames": 4,
                       "recording:completion_outcome": "complete", "element_size_um": [1.0, 0.1, 0.1],
                       "axes": "TYX", "acquisition:start_time": "2026-11-30T14:22:05+00:00"}.items():
        attrs.add(name, good, f"APD/data/{name}")
    attrs.add(key, value, f"APD/data/{key}")
    context = ms.RecordingContext(attrs=attrs, shape=(4, 15, 20), dtype="uint16", detector="APD")
    section = ms.ImSwitchRecordingReader().section(context)
    _assert_accounted(section)
    text = summary_to_text(ms.MetadataSummary("x", "x", sections=[section]))
    assert text


def test_a_failing_card_becomes_a_note_and_its_keys_fall_to_other(monkeypatch, scan_file):
    def broken(self, card):
        card.used.add("Laser:405 (ON):Value")
        raise RuntimeError("boom")

    monkeypatch.setattr(ms.ImSwitchRecordingReader, "_lasers", broken)
    section = _only_section(summarise(read_metadata_tree(scan_file)))
    lasers = _card(section, "Lasers")
    assert "boom" in lasers.error
    assert "Laser:405 (ON):Value" in section.other
    _assert_accounted(section)


# -- plain text ----------------------------------------------------------------------------

def test_the_plain_text_summary_is_aligned_and_complete(scan_file):
    summary = summarise(read_metadata_tree(scan_file))
    text = summary_to_text(summary)
    lines = text.splitlines()
    assert lines[0] == "Summary: rec.hdf5"
    assert lines[2] == "Acquisition"
    assert any(line.split() == ["Outcome", "✓", "complete", "(4", "of", "4", "frames)"] for line in lines)
    assert any(line.split()[:3] == ["488", "(EXC)", "on"] and "31 mW (follows Live)" in line for line in lines)
    laser_header = next(index for index, line in enumerate(lines) if line.strip().startswith("Laser "))
    header, rule = lines[laser_header], lines[laser_header + 1]
    assert set(rule.strip()) <= {"-", " "}
    # Columns line up: every row starts its "On" value where the header does.
    column = header.index("On")
    for row in lines[laser_header + 2: laser_header + 5]:
        assert row[column:column + 3].strip() in ("on", "off")
    for title in ("Acquisition", "Image", "Scan", "Lasers", "Detectors", "Recording", "Other"):
        assert title in lines
    json.dumps(ms.summary_to_dict(summary))      # the export's section is JSON


def test_numbers_are_formatted_without_inventing_precision():
    assert ms.format_number(0.1) == "0.1" and ms.format_number(20.0) == "20"
    assert ms.format_number(2e-05) == "2e-05" and ms.format_number(float("nan")) == "NaN"
    assert ms._seconds(2e-05) == "20 µs" and ms._seconds(0.001) == "1 ms" and ms._seconds(0) == "0 s"
    assert ms._seconds(1.5) == "1.5 s" and ms._seconds(3e-9) == "3 ns" and ms._seconds(0.000999999) == "1 ms"
    assert ms.unit_name("um") == "µm" and ms.unit_name("micrometer") == "µm" and ms.unit_name("") == ""
    assert math.isnan(ms._number("nan"))


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.


# -- what took part, SLM, focus lock, setup mode, time axis -----------------------------


def _new_recording(tmp_path, fmt, name="new", **kwargs):
    attrs = R.participants_attrs()
    attrs.update(R.device_state_attrs())
    suffix = ".ome.tiff" if fmt == "tiff" else f".{fmt}"
    return R.record(tmp_path / f"{name}{suffix}", {"APD": attrs}, fmt=fmt, **kwargs)


@pytest.fixture(scope="module", params=["hdf5", "zarr", "tiff"])
def new_section(request, tmp_path_factory):
    path = _new_recording(tmp_path_factory.mktemp(request.param), request.param)
    summary = summarise(read_metadata_tree(path))
    assert summary is not None, request.param
    return _only_section(summary)


def test_a_recording_with_a_participants_block_says_what_took_part_in_every_format(new_section):
    card = _card(new_section, "Took part")
    assert _field(card, "Detector").text == "APD"
    assert _field(card, "Scan").text == "ran, fired 405 (ON)"
    line = _field(card, "Laser 405 (ON)")
    assert "405 nm" in line.text and "analog" in line.text
    assert "fired by the scan" in line.text
    assert "13.5 mW" in _field(card, "Laser 488 (EXC)").text
    assert _field(card, "Laser 488 (EXC)").text.startswith("on;") and "direct control" in _field(card, "Laser 488 (EXC)").text
    assert _field(card, "Scanned").text == "X, Y"
    assert _field(card, "Positioned only").text == "Z"
    assert "Participants:json" in _field(card, "Detector").keys


def test_a_gated_laser_without_light_is_never_called_fired(new_section):
    card = _card(new_section, "Took part")
    assert "640" not in _field(card, "Scan").text
    assert _field(card, "Gate driven, no light").text == "640 (EXC)"


def test_a_laser_the_scan_gated_without_power_is_named_and_is_not_a_laser_row(new_section):
    card = _card(new_section, "Took part")
    assert _field(card, "Gate driven, no light").text == "640 (EXC)"
    assert "Laser 640 (EXC)" not in dict(card.fields)
    assert set(_rows(_table(_card(new_section, "Lasers"), "Laser"))) == {"405 (ON)", "488 (EXC)"}


def test_lasers_and_detectors_show_only_what_took_part_and_name_the_rest_with_their_keys(new_section):
    lasers = _card(new_section, "Lasers")
    rest = _field(lasers, "Not part of this recording")
    assert rest.text == "561 (EXC)"
    assert "Laser:561 (EXC):Enabled" in rest.keys and "Laser:561 (EXC):Value" in rest.keys
    detectors = _card(new_section, "Detectors")
    assert set(_rows(_table(detectors, "Detector"))) == {"APD"}
    other = _field(detectors, "Not part of this recording")
    assert other.text == "APD 2" and "Detector:APD 2:Model" in other.keys
    assert not [key for key in new_section.other if key.startswith(("Laser:", "Detector:", "Participants:"))]
    _assert_accounted(new_section)


def test_slm_focus_lock_and_setup_mode_get_their_own_cards(new_section):
    slm = _card(new_section, "SLM")
    assert _field(slm, "SLM").text == "SLM 1"
    assert _field(slm, "Control mode").text == "editor"
    assert _field(slm, "Configuration").text == "lattice"
    assert "SLM:SLM 1:ConfigPath" in _field(slm, "Configuration").keys
    assert _field(slm, "Focal lengths").text == "main 200 mm"
    assert _field(slm, "Observation plane").text == "image"
    patterns = _field(slm, "Patterns").text
    assert "patterns grating" in patterns and "aberrations (1 term)" in patterns and "corrections flat" in patterns
    assert "tilt" not in patterns
    lock = _card(new_section, "Focus lock")
    assert (_field(lock, "State").text, _field(lock, "Locked").text) == ("locked", "yes")
    assert _field(lock, "Set point").text == "412.5 px"
    assert {"FocusLock:SetPoint", "FocusLock:SetPointUnit"} <= set(_field(lock, "Set point").keys)
    modes = _card(new_section, "Setup mode")
    assert (_field(modes, "illumination").text, _field(modes, "detection").text) == ("widefield", "camera")
    assert not [key for key in new_section.other if key.startswith(("SLM:", "FocusLock:", "SetupMode:"))]


def test_an_unexpected_key_in_a_new_family_still_lands_in_other(tmp_path):
    attrs = R.participants_attrs()
    attrs.update(R.device_state_attrs())
    attrs.update({"SLM:SLM 1:Mystery": 7, "FocusLock:Extra": "x", "Participants:extra": 1})
    section = _only_section(summarise(read_metadata_tree(R.record(tmp_path / "x.hdf5", {"APD": attrs}))))
    assert {"SLM:SLM 1:Mystery", "FocusLock:Extra", "Participants:extra"} <= set(section.other)
    _assert_accounted(section)


def test_a_snap_style_state_with_nothing_held_reads_plainly(tmp_path):
    attrs = R.participants_attrs()
    attrs.update({"SLM:SLM 1:ControlMode": "fast_config", "SLM:SLM 1:ConfigName": None, "SLM:SLM 1:Patterns": None,
                  "SLM:SLM 1:FocalLengths": {}, "FocusLock:State": "unlocked", "FocusLock:Locked": False,
                  "FocusLock:SetPoint": None, "SetupMode:LastApplied": {}})
    section = _only_section(summarise(read_metadata_tree(R.record(tmp_path / "n.hdf5", {"APD": attrs}))))
    slm = _card(section, "SLM")
    assert _field(slm, "Patterns").text.startswith("not recorded for this mode")
    assert _field(slm, "Focal lengths").text == "none exposed"
    assert _field(_card(section, "Focus lock"), "Locked").text == "no"
    assert _field(_card(section, "Focus lock"), "Set point").text == "none held"
    assert _field(_card(section, "Setup mode"), "Last applied").text == "no mode applied"
    _assert_accounted(section)


def test_a_participants_block_of_another_schema_is_not_trusted(tmp_path):
    attrs = scan_attrs("APD")
    attrs.update({"Participants:schema": "other/2", "Participants:json": json.dumps({"schema": "other/2"})})
    section = _only_section(summarise(read_metadata_tree(R.record(tmp_path / "o.hdf5", {"APD": attrs}))))
    assert [card.title for card in section.cards if card.title == "Took part"] == []
    assert {"Participants:json", "Participants:schema"} <= set(section.other)
    assert set(_rows(_table(_card(section, "Lasers"), "Laser"))) == {"405 (ON)", "488 (EXC)", "561 (EXC)"}


def test_a_file_without_a_block_lists_every_laser_and_detector_as_before(scan_file):
    section = _only_section(summarise(read_metadata_tree(scan_file)))
    assert "Took part" not in [card.title for card in section.cards]
    assert not [card.title for card in section.cards if card.title in ("SLM", "Focus lock", "Setup mode")]
    lasers = _card(section, "Lasers")
    assert set(_rows(_table(lasers, "Laser"))) == {"405 (ON)", "488 (EXC)", "561 (EXC)"}
    assert "Not part of this recording" not in dict(lasers.fields)
    detectors = _card(section, "Detectors")
    assert set(_rows(_table(detectors, "Detector"))) == {"APD", "APD 2"}
    assert "Not part of this recording" not in dict(detectors.fields)
    _assert_accounted(section)


def test_a_legacy_zarr_recording_with_series_objects_in_the_root_summarises_unchanged(tmp_path):
    import zarr

    path = R.scan_recording(tmp_path / "old.zarr", fmt="zarr")
    before = summary_to_text(summarise(read_metadata_tree(path)))
    root = zarr.open(str(path), mode="r+")
    root.attrs["ome"] = {"version": "0.5", "series": [{"path": "APD"}]}      # the pre-collection layout
    after = summarise(read_metadata_tree(path))
    assert [c.title for c in _only_section(after).cards if c.title == "Took part"] == []
    text = summary_to_text(after)
    for title in ("Acquisition", "Image", "Scan", "Lasers", "Detectors", "Stage and positioners", "Recording"):
        assert title in text
    assert set(_rows(_table(_card(_only_section(after), "Lasers"), "Laser"))) == {"405 (ON)", "488 (EXC)", "561 (EXC)"}
    assert before.split("Other")[0] == text.split("Other")[0]


def test_the_one_frame_wrapper_of_a_volume_claims_no_time_interval(tmp_path):
    path = R.record(tmp_path / "vol.hdf5", {"APD": scan_attrs("APD")}, frames=1, shape=(5, 15, 20))
    image = _card(_only_section(summarise(read_metadata_tree(path))), "Image")
    row = _rows(_table(image, "Axis"))["T"]
    assert row["Pixels"].text == "1" and row["Pixel size"].text == "one frame" and row["Extent"].text == "—"
    assert " s" not in row["Pixel size"].text


def test_a_frame_axis_whose_interval_is_not_known_says_so_instead_of_a_duration():
    attrs = ms.Attrs()
    for name, value in {"axes": "TYX", "element_size_um": [1.0, 0.1, 0.1], "time_interval_known": False}.items():
        attrs.add(name, value, f"APD/{name}")
    section = ms.ImSwitchRecordingReader().section(ms.RecordingContext(attrs=attrs, shape=(6, 15, 20), dtype="uint16",
                                                                      detector="APD"))
    row = _rows(_table(_card(section, "Image"), "Axis"))["T"]
    assert row["Pixel size"].text == "no interval" and row["Pixel size"].keys == ("time_interval_known",)
    assert "time_interval_known" in section.consumed


def test_an_ome_tiff_recording_gets_a_summary_with_axes_and_pixel_sizes(tmp_path):
    path = _new_recording(tmp_path, "tiff")
    summary = summarise(read_metadata_tree(path))
    section = _only_section(summary)
    assert section.label == "APD"
    image = _card(section, "Image")
    rows = _rows(_table(image, "Axis"))
    assert rows["X"]["Pixel size"].text == "0.1 µm" and rows["Y"]["Extent"].text == "1.5 µm"
    assert _field(_card(section, "Acquisition"), "Measurement").text == "Advanced scan"
    cell = _rows(_table(_card(section, "Lasers"), "Laser"))["405 (ON)"]["Live power"]
    assert cell.text == "12.5 mW" and cell.paths and cell.paths[0].startswith("ome_metadata/")
    tree = read_metadata_tree(path)
    assert tree.find(cell.paths[0]) is not None


def test_a_foreign_ome_tiff_without_imswitch_keys_gets_no_summary(tmp_path):
    import tifffile

    path = tmp_path / "foreign.ome.tiff"
    tifffile.imwrite(path, np.zeros((3, 4, 5), np.uint16), metadata={"axes": "ZYX"})
    assert summarise(read_metadata_tree(path)) is None
