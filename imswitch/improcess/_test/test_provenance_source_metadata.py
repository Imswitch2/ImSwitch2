"""A result carries the complete metadata of the recording it was made from.

ImControl writes a recording's settings -- ``ScanStage:*``, ``Laser:*``,
``Detector:*`` -- as attributes beside its pixels. Before this, a result made
from it kept a path, a fingerprint and a digest of those attributes, and
nothing else: moved or deleted, the recording took its scan settings with it.
The source node of the provenance graph now carries them, complete and
exactly (``attrs``, plus what the container keeps outside them), and every
saved format carries the graph. Everything here runs on real files.
"""

import json
import os
import shutil
from pathlib import Path

import h5py
import numpy as np
import pytest
import zarr

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.model.DataObj import DataObj  # noqa: E402
from imswitch.improcess.model.metadata_tree import (  # noqa: E402
    NOT_RECORDED_NOTE,
    RECORDING_METADATA_NOTE,
    RECORDING_METADATA_PATH,
    metadata_tree_from_result,
)
from imswitch.improcess.model.provenance import (  # noqa: E402
    MAX_PAYLOAD_BYTES,
    SOURCE_METADATA_KEYS,
    attrs_digest,
    decode_metadata,
    describe_source,
    encode_metadata,
    graph_of,
    set_graph,
    source_attrs_verified,
    source_metadata,
    source_nodes,
    validate_graph,
)
from imswitch.improcess.model.provenance_io import read_provenance  # noqa: E402
from imswitch.improcess.model.save_protocol import ProvenanceDocument  # noqa: E402
from imswitch.improcess.workflows import (  # noqa: E402
    Process,
    Reconstruct,
    Save,
    Source,
    Workflow,
    bootstrap_registry,
    run,
    workflow_from_file,
)

LONG = 100_000
NESTED = json.dumps({"scan": {"axes": ["X", "Y"], "steps_um": [0.05, 0.05]}, "note": "µ-scan"})


@pytest.fixture(scope="module")
def registry():
    return bootstrap_registry(user_plugins=False)


def _recording(path, *, seed=0, long=True, tag="A"):
    """An HDF5 recording laid out the way ImControl writes one.

    Root attributes, a detector group carrying its OME-XML, the detector's
    ``data`` with the settings, and a ``metadata/Laser`` group. ``libver``
    latest so an attribute of 1e5 elements fits in the object header.
    """
    rng = np.random.default_rng(seed)
    with h5py.File(path, "w", libver="latest") as handle:
        handle.attrs["rec_mode"] = "recording"
        handle.attrs["timestamp"] = np.float64(1.7e9)                 # shadowed by the dataset's
        group = handle.create_group("Camera")
        group.attrs["ome_xml"] = '<OME><Image Name="Camera"/></OME>'
        data = group.create_dataset("data", data=rng.integers(0, 4000, (3, 24, 24)).astype(np.uint16))
        attrs = data.attrs
        attrs["ScanStage:axis_step_size"] = np.array([0.05, 0.05, 1.0])
        attrs["ScanStage:axis_length"] = np.array([1.2, 1.2, 0.0], dtype=np.float32)
        attrs["ScanStage:scan_devices"] = np.array(["X", "Y", "Z"], dtype=h5py.string_dtype())
        attrs["ScanStage:n_steps"] = np.int64(24)
        attrs["ScanStage:dwell_s"] = np.float32(2.5e-5)
        attrs["Laser:488:Value"] = 12
        attrs["Detector:Camera:Model"] = f"mock µ-cam {tag}"
        attrs["Detector:Camera:Serial"] = np.bytes_(b"\x00SN\xff42")
        attrs["ScanStage:scan_schedule"] = NESTED
        attrs["timestamp"] = np.float64(1.7e9 + 5)
        attrs["axes"] = ["T", "Y", "X"]
        if long:
            attrs["ScanStage:positions_um"] = rng.random(LONG)
            attrs["notes"] = "n" * LONG
        laser = group.create_group("metadata").create_group("Laser")
        laser.attrs["561:Enabled"] = True
    return Path(path)


def _zarr_recording(path):
    root = zarr.open_group(str(path), mode="w")
    root.attrs.update({"rec_mode": "snap", "timestamp": 1.7e9})
    group = root.create_group("Camera")
    group.attrs["ome"] = {"version": "0.5", "note": "detector group"}
    array = group.create_array("data", shape=(2, 16, 16), dtype="uint16")
    array[...] = np.arange(2 * 16 * 16, dtype=np.uint16).reshape(2, 16, 16)
    array.attrs.update({
        "ScanStage:axis_step_size": [0.1, 0.1, 1.0],
        "Laser:488:Value": 7.5,
        "Detector:Camera:Model": "zarr cam",
        "ScanStage:scan_schedule": json.loads(NESTED),
        "axes": ["T", "Y", "X"],
    })
    return Path(path)


def _as_read(path):
    """The recording's attributes exactly as ImProcess reads them."""
    data_obj = DataObj(Path(path).name, None, path=str(path))
    data_obj.checkAndOpenData()
    try:
        return dict(data_obj.attrs)
    finally:
        data_obj.checkAndUnloadData()


def _assert_identical(actual, expected, where=""):
    """Same keys, same types, same values (arrays: dtype, shape, elements)."""
    if isinstance(expected, dict):
        assert isinstance(actual, dict), where
        assert sorted(actual) == sorted(expected), (where, set(actual) ^ set(expected))
        for key in expected:
            _assert_identical(actual[key], expected[key], f"{where}/{key}")
        return
    assert type(actual) is type(expected), (where, type(actual), type(expected))
    if isinstance(expected, np.ndarray):
        assert actual.dtype == expected.dtype and actual.shape == expected.shape, where
        if expected.dtype.kind == "f":
            np.testing.assert_array_equal(actual, expected, err_msg=where)
        else:
            assert actual.tolist() == expected.tolist(), where
        return
    if isinstance(expected, np.generic):
        assert actual.dtype == expected.dtype, where
    if isinstance(expected, (list, tuple)):
        assert len(actual) == len(expected), where
        for index, (a, b) in enumerate(zip(actual, expected)):
            _assert_identical(a, b, f"{where}[{index}]")
        return
    assert actual == expected, where


def _pipeline(source, fmt, *, out_dir, registry, extra_steps=()):
    """source -> view-only -> filter (-> extra) -> save, as the CLI runs it."""
    last = extra_steps[-1].id if extra_steps else "blur"
    workflow = Workflow("w", [
        Source("raw", path=str(source)),
        Reconstruct("view", "view-only", inputs=["raw"]),
        Process("blur", "filter", {"method": "gaussian", "radius": 1.0}, inputs=["view"]),
        *extra_steps,
        Save("out", input=last, fmt=fmt),
    ])
    with run(workflow, registry=registry, out_dir=out_dir) as report:
        result = report.result(last)
        receipt = report.receipts[0]
    return result, receipt


def _only(entries):
    assert len(entries) == 1, list(entries)
    return next(iter(entries.values()))


_MEAN = Process("mean", "python", {"code": "out = float(data.mean())"}, inputs=["blur"])
FORMATS = {"hdf5": (), "zarr": (), "tiff": (), "csv": (_MEAN,)}


# -- every format, read back exactly ---------------------------------------------------

@pytest.mark.parametrize("fmt", sorted(FORMATS))
def test_every_saved_format_carries_the_recording_metadata_exactly(registry, tmp_path, fmt):
    raw = _recording(tmp_path / "rec.hdf5")
    expected = _as_read(raw)
    assert "ScanStage:axis_step_size" in expected and len(expected["notes"]) == LONG
    result, receipt = _pipeline(raw, fmt, out_dir=tmp_path / "out", registry=registry,
                                extra_steps=FORMATS[fmt])
    if fmt == "csv":
        assert [path.name for path in receipt.files][1].endswith(".provenance.json")

    entry = _only(source_metadata(read_provenance(receipt.primary)))
    # Complete and unchanged: types and values, the 1e5-element array and the
    # 1e5-character string included -- no format truncates them.
    _assert_identical(entry["attrs"], expected)
    assert entry["attrs_verified"] is True
    assert entry["path"] == str(raw) and entry["dataset"] == "Camera"
    # What the merged attributes do not carry: the detector group's OME-XML,
    # and the root attribute a dataset attribute of the same name shadows.
    assert entry["group_attrs"] == {"Camera": {"ome_xml": '<OME><Image Name="Camera"/></OME>'}}
    _assert_identical(entry["file_attrs"], {"timestamp": np.float64(1.7e9)})
    # The same as the result in memory says.
    _assert_identical(_only(source_metadata(result))["attrs"], expected)


def test_the_stored_copy_hashes_to_the_recorded_digest(registry, tmp_path):
    raw = _recording(tmp_path / "rec.hdf5", long=False)
    _result, receipt = _pipeline(raw, "hdf5", out_dir=tmp_path / "out", registry=registry)
    (node_id, description), = source_nodes(read_provenance(receipt.primary))
    digest = description["fingerprint"]["attrs_digest"]
    assert attrs_digest(decode_metadata(description["attrs"])) == digest
    assert digest == attrs_digest(_as_read(raw))
    assert source_attrs_verified(description) is True
    tampered = json.loads(json.dumps(description))
    tampered["attrs"]["Laser:488:Value"] = 13
    assert source_attrs_verified(tampered) is False


def test_the_encoding_round_trips_what_containers_return():
    values = {
        "f32": np.float32(1.5), "i64": np.int64(-3), "u16": np.uint16(7), "bool": np.bool_(True),
        "bytes": b"\x00\xff", "npbytes": np.bytes_(b"ab"), "npstr": np.str_("µ"),
        "big_endian": np.arange(4, dtype=">u2"), "nonfinite": np.array([1.0, np.nan, -np.inf]),
        "nan": float("nan"), "objects": np.array(["a", "bc"], dtype=object),
        "structured": np.array([(1, b"x")], dtype=[("n", "<i4"), ("s", "S1")]),
        "complex": np.complex64(1 + 2j), "unicode": np.array(["ab", "c"]), "tuple": (1, "x"),
        "marker_like": {"__bytes__": "not bytes"}, "nested": {"a": [1, {"b": np.int8(2)}]},
    }
    text = json.dumps(encode_metadata(values), allow_nan=False)     # strict JSON, no bare NaN
    back = decode_metadata(json.loads(text))
    for key, value in values.items():
        if key in ("nan",):
            assert np.isnan(back[key])
        elif key == "nonfinite":
            np.testing.assert_array_equal(back[key], value)
        elif key == "structured":
            assert back[key].dtype == value.dtype and back[key].tolist() == value.tolist()
        else:
            _assert_identical(back[key], value, key)
    assert attrs_digest(back) == attrs_digest(values)


def test_a_zarr_recording_as_source(registry, tmp_path):
    raw = _zarr_recording(tmp_path / "rec.zarr")
    expected = _as_read(raw)
    assert expected["Detector:Camera:Model"] == "zarr cam"
    _result, receipt = _pipeline(raw, "hdf5", out_dir=tmp_path / "out", registry=registry)
    entry = _only(source_metadata(read_provenance(receipt.primary)))
    _assert_identical(entry["attrs"], expected)
    assert entry["attrs_verified"] is True
    assert entry["group_attrs"] == {"Camera": {"ome": {"version": "0.5", "note": "detector group"}}}


def test_a_result_made_from_two_recordings_carries_both_separately(registry, tmp_path):
    first = _recording(tmp_path / "a.hdf5", seed=1, long=False, tag="A")
    second = _recording(tmp_path / "b.hdf5", seed=2, long=False, tag="B")
    workflow = Workflow("w", [
        Source("a", path=str(first)), Source("b", path=str(second)),
        Reconstruct("ra", "view-only", inputs=["a"]), Reconstruct("rb", "view-only", inputs=["b"]),
        Process("merge", "channel-merge", inputs=["ra", "rb"]),
        Save("out", input="merge", fmt="hdf5"),
    ])
    with run(workflow, registry=registry, out_dir=tmp_path / "out") as report:
        saved = report.receipts[0].primary
    entries = source_metadata(read_provenance(saved))
    assert len(entries) == 2
    by_path = {entry["path"]: entry for entry in entries.values()}
    _assert_identical(by_path[str(first)]["attrs"], _as_read(first))
    _assert_identical(by_path[str(second)]["attrs"], _as_read(second))
    assert by_path[str(first)]["attrs"]["Detector:Camera:Model"].endswith("A")


@pytest.mark.parametrize("fmt", ["hdf5", "zarr", "tiff"])
def test_save_load_process_save_keeps_it_once(registry, tmp_path, fmt):
    raw = _recording(tmp_path / "rec.hdf5", long=False)
    expected = _as_read(raw)
    _first, receipt = _pipeline(raw, fmt, out_dir=tmp_path / "one", registry=registry)
    # Loaded back into ImProcess as data, processed again, saved again.
    again, receipt2 = _pipeline(receipt.primary, fmt, out_dir=tmp_path / "two", registry=registry)
    for carrier in (again, read_provenance(receipt2.primary)):
        entries = source_metadata(carrier)
        originals = [entry for entry in entries.values() if entry["path"] == str(raw)]
        assert len(originals) == 1                                     # once
        _assert_identical(originals[0]["attrs"], expected)
        assert originals[0]["via"] == [str(receipt.primary)]
        assert len(source_nodes(carrier)) == 1                          # one source node: the saved file
    # And the original recording can go: nothing depended on it.
    raw.unlink()
    entries = source_metadata(read_provenance(receipt2.primary))
    _assert_identical(next(e for e in entries.values() if e.get("via"))["attrs"], expected)


def test_the_processed_result_does_not_take_the_recording_keys(registry, tmp_path):
    raw = _recording(tmp_path / "rec.hdf5", long=False)
    result, receipt = _pipeline(raw, "hdf5", out_dir=tmp_path / "out", registry=registry)
    keys = set(_as_read(raw))
    recording_keys = {key for key in keys if ":" in key}
    assert recording_keys and not recording_keys & set(result.metadata)
    with h5py.File(receipt.primary, "r") as handle:
        own = set(handle.attrs) | set(handle["data"].attrs)
    assert not recording_keys & own


def test_many_steps_on_one_source_reference_one_record(registry, tmp_path):
    raw = _recording(tmp_path / "rec.hdf5", long=False)
    steps = (
        Process("blur2", "filter", {"method": "gaussian", "radius": 1.0}, inputs=["blur"]),
        Process("blur3", "filter", {"method": "gaussian", "radius": 1.0}, inputs=["blur2"]),
    )
    result, _receipt = _pipeline(raw, "hdf5", out_dir=tmp_path / "out", registry=registry, extra_steps=steps)
    graph = graph_of(result)
    assert len(source_nodes(graph)) == 1
    text = json.dumps(graph)
    assert text.count("Detector:Camera:Serial") == 1                  # not copied per step


# -- chains, loops, maps ---------------------------------------------------------------

def test_chained_reconstructors_a_looped_step_and_a_map_keep_it(registry, tmp_path):
    import sys

    examples = Path(__file__).resolve().parents[3] / "examples" / "improcess_workflows"
    sys.path.insert(0, str(examples))
    from _synthetic import write_side_by_side_snouty

    raw, _ = write_side_by_side_snouty(tmp_path / "lapse.h5", timepoints=2)
    expected = _as_read(raw)
    for name, last in (("snouty_side_by_side_timelapse.yaml", "mona"),
                       ("snouty_side_by_side_timelapse_map.yaml", "per_t")):
        workflow = Workflow.load(examples / name)
        workflow.steps[:] = [s for s in workflow.steps if not isinstance(s, Save)]
        workflow.steps.append(Save("out", input=last, fmt="hdf5"))
        with run(workflow, registry=registry, bindings={"raw": str(raw)}, out_dir=tmp_path / name) as report:
            graph = graph_of(report.result(last))
            saved = report.receipts[0].primary
        ops = {node["op"] for node in graph["nodes"].values()}
        assert ("map" in ops) == name.endswith("_map.yaml")
        if "map" not in ops:
            looped = [node for node in graph["nodes"].values() if node.get("iterated_over")]
            assert looped                                              # an auto-indexed step
        for carrier in (graph, read_provenance(saved)):
            assert len(source_nodes(carrier)) == 1
            _assert_identical(_only(source_metadata(carrier))["attrs"], expected)


def test_a_time_lapse_records_every_member_it_read(tmp_path):
    from imswitch.improcess._test._lapse_recordings import record_lapse
    from imswitch.improcess.model.lapse_source import TIME_LAPSE_SOURCE_KIND, discover_time_lapse
    from imswitch.improcess.reconstructors.run import run_reconstruction
    from imswitch.improcess.reconstructors.time_lapse import TimeLapseReconstructor

    paths = record_lapse(tmp_path / "lapse", 3)
    index = discover_time_lapse(paths[0])
    data_obj = DataObj.fromMetadataSource(index.name, index.anchor.path, TIME_LAPSE_SOURCE_KIND, index)
    made = run_reconstruction(TimeLapseReconstructor(), data_obj, {})
    entry = _only(source_metadata(made.result))
    lapse = entry["lapse"]
    assert lapse["members_read"] is True and lapse["unreadable"] == []
    assert [Path(member["path"]) for member in lapse["members"]] == [Path(p) for p in paths]
    for member, path in zip(lapse["members"], paths):
        _assert_identical(member["attrs"], _as_read(path))
    # Lossless as differences from the anchor, not 3 copies of the settings.
    assert all(len(member["attrs_changed"]) < len(member["attrs"]) for member in lapse["members"][1:])
    # The run reports the description it recorded, not a second reading.
    assert made.source == source_nodes(made.result)[0][1]


def test_describing_a_source_reads_no_pixels(tmp_path):
    raw = _recording(tmp_path / "rec.hdf5")
    data_obj = DataObj(raw.name, None, path=str(raw))
    data_obj.checkAndOpenData()
    description = describe_source(data_obj)
    assert not data_obj.dataLoaded
    assert set(SOURCE_METADATA_KEYS[:3]) <= set(description)
    assert "attrs" not in description["fingerprint"]
    assert set(describe_source(data_obj, metadata=False)) == {"kind", "path", "dataset", "name", "fingerprint"}
    data_obj.checkAndUnloadData()


# -- compatibility ---------------------------------------------------------------------

def _old_document(document):
    """``document`` as an ImSwitch without this change wrote it."""
    graph = json.loads(json.dumps(document.graph))
    for node in graph["nodes"].values():
        if node.get("op") == "source":
            for key in SOURCE_METADATA_KEYS:
                node["source"].pop(key, None)
    return ProvenanceDocument(graph=graph, artifact=document.artifact, history=document.history)


def test_an_old_provenance_loads_replays_and_has_no_recording_metadata(registry, tmp_path):
    raw = _recording(tmp_path / "rec.hdf5", long=False)
    result, receipt = _pipeline(raw, "tiff", out_dir=tmp_path / "out", registry=registry)
    new = read_provenance(receipt.primary)
    old_path = tmp_path / "old.provenance.json"
    old_path.write_text(_old_document(new).to_json(), encoding="utf-8")
    old = read_provenance(old_path)
    assert source_metadata(old) == {}
    assert source_nodes(old) and "attrs" not in source_nodes(old)[0][1]

    replays = [workflow_from_file(path, registry=registry) for path in (receipt.primary, old_path)]
    assert [s.to_dict() for s in replays[0].workflow.steps] == [s.to_dict() for s in replays[1].workflow.steps]
    # The recorded metadata is never a parameter of the replayed workflow.
    assert not any("ScanStage" in json.dumps(s.to_dict()) for s in replays[0].workflow.steps)
    outputs = []
    for index, replay in enumerate(replays):
        last = [s for s in replay.workflow.steps if not isinstance(s, Save)][-1]
        with run(replay.workflow, registry=registry, out_dir=tmp_path / f"replay{index}", mode="replay") as again:
            outputs.append(np.asarray(again.result(last.id).data))
    np.testing.assert_array_equal(outputs[0], outputs[1])
    np.testing.assert_array_equal(outputs[0], np.asarray(result.data))


def test_strict_loading_and_validation_accept_the_record(registry, tmp_path):
    raw = _recording(tmp_path / "rec.hdf5")
    _result, receipt = _pipeline(raw, "hdf5", out_dir=tmp_path / "out", registry=registry)
    document = read_provenance(receipt.primary)
    again = ProvenanceDocument.from_dict(json.loads(document.to_json()), strict=True)
    assert again.graph == document.graph
    assert ProvenanceDocument.from_json(document.to_json(), strict=True).graph == document.graph
    validate_graph(document.graph)


def test_the_recording_metadata_has_its_own_size_budget():
    from imswitch.improcess.model.provenance import ProvenanceError, make_node, new_graph

    big = {"positions": np.zeros(MAX_PAYLOAD_BYTES // 2)}       # ~1.6 bytes per element as JSON
    node_id, node = make_node("source", source={"kind": "file", "path": "x.h5", "attrs": encode_metadata(big)},
                              outputs=("data",))
    graph = new_graph({node_id: node}, node_id, "data")
    assert len(json.dumps(graph)) > MAX_PAYLOAD_BYTES
    validate_graph(graph)                                      # the recording's size is its own
    node["params"] = {"x": "y" * (MAX_PAYLOAD_BYTES + 1)}
    with pytest.raises(ProvenanceError, match="limit"):
        validate_graph(graph)


# -- the Metadata panel ----------------------------------------------------------------

def test_the_metadata_panel_shows_the_recording_under_the_provenance(registry, tmp_path):
    raw = _recording(tmp_path / "rec.hdf5", long=False)
    result, receipt = _pipeline(raw, "hdf5", out_dir=tmp_path / "out", registry=registry)
    tree = metadata_tree_from_result(result)
    group = tree.find(RECORDING_METADATA_PATH)
    assert group is not None and group.value == RECORDING_METADATA_NOTE
    provenance = tree.find("/provenance")
    assert provenance.children[0] is group                    # first, before the raw graph
    (recording,) = group.children
    assert recording.name == "rec.hdf5 :: Camera"
    names = {node.name: node for node in recording.iter_nodes()}
    assert names["ScanStage:n_steps"].value == np.int64(24)
    assert isinstance(names["ScanStage:axis_step_size"].value, np.ndarray)
    assert "ome_xml" in names and names["attributes match the recorded digest"].value is True
    # The raw graph points there instead of repeating the encoded values.
    graph_text = json.dumps([n.value for n in tree.find("/provenance/graph").iter_nodes()], default=str)
    assert "Detector:Camera:Serial" not in graph_text

    old = _old_document(read_provenance(receipt.primary))
    stale = type(result)("old", np.zeros((2, 2)), ["Y", "X"])
    set_graph(stale, old.graph)
    (note,) = metadata_tree_from_result(stale).find(RECORDING_METADATA_PATH).children
    assert note.value == NOT_RECORDED_NOTE


def test_a_tiff_source_records_its_description(registry, tmp_path):
    raw = _recording(tmp_path / "rec.hdf5", long=False)
    _first, receipt = _pipeline(raw, "tiff", out_dir=tmp_path / "one", registry=registry)
    copy = tmp_path / "copy.ome.tif"
    shutil.copy(receipt.primary, copy)
    data_obj = DataObj(copy.name, None, path=str(copy))
    data_obj.checkAndOpenData()
    description = describe_source(data_obj)
    data_obj.checkAndUnloadData()
    file_attrs = decode_metadata(description["file_attrs"])
    assert file_attrs["tiff:ImageDescription"].lstrip().startswith("<?xml") or "<OME" in file_attrs["tiff:ImageDescription"]


def test_a_tiling_run_records_its_manifest(tmp_path):
    manifest = tmp_path / "tiles.json"
    content = {"format": "imswitch-tiling", "pixel_size_um": [0.1, 0.1],
               "tiles": [{"id": 0, "stage_um": [0.0, 0.0], "file": "tile_0000.h5"}]}
    manifest.write_text(json.dumps(content), encoding="utf-8")
    data_obj = DataObj.fromMetadataSource(tmp_path.name, manifest, "tiling-manifest", None)
    description = describe_source(data_obj)
    assert decode_metadata(description["manifest_document"]) == content
    assert decode_metadata(description["attrs"]) == {}


# -- save and reload, again and again --------------------------------------------------

def _realistic_recording(path):
    """~12 KB of attributes in ImControl's shape: an Advanced scan's ScanStage and
    ScanTTL keys (JSON-encoded maps, as HDF5Storer writes what h5py cannot hold),
    lasers, positioners, detectors, the acquisition layout and ``recording:*``."""
    from imswitch.imcommon.model.acquisition_layout import ACQUISITION_LAYOUT_SCHEMA, encode_acquisition_layout
    from imswitch.imcontrol.controller.controllers._acquisition_layout_source import build_advanced_scan_layouts

    lasers, devices = ("405", "488", "561"), ("405", "488", "561", "APD")
    attrs = {
        "ScanStage:axis_length": np.array([20.0, 20.0, 0.0]), "ScanStage:axis_step_size": np.array([0.1, 0.1, 1.0]),
        "ScanStage:axis_centerpos": np.array([0.0, 0.0, 0.0]), "ScanStage:axis_startpos": np.array([[0.0], [0.0], [0.0]]),
        "ScanStage:axis_order": "X,Y,Z", "ScanStage:sequence_time": np.float64(1e-5), "ScanStage:img_dims": np.array([200, 200]),
        "ScanStage:scan_devices": np.array(["X", "Y", "Z"], dtype=h5py.string_dtype()),
        "ScanStage:scan_schedule": "json:" + json.dumps({
            "policy": {"id": "advanced-compatible-v1", "contents": {"rounding": {"step": "nearest", "grid_s": 1e-5}}},
            "grid_s": 1e-5, "approach_s": 1e-3,
            "changes": [{"quantity": "event_edges", "where": f"{d} ttl start", "requested_s": 1.5e-5, "realized_s": 2e-5}
                        for d in devices],
            "sources": [{"quantity": "timing grid", "value": 1e-5, "unit": "s", "source": "scan.sampleRate (100000 Hz)"}] * 30}),
        "ScanStage:x_positions_um": np.linspace(-10.0, 10.0, 200),
        "ScanTTL:target_device": np.array(list(devices), dtype=h5py.string_dtype()),
        "ScanTTL:sequence_time": np.float64(1e-5),
    }
    for key in ("TTL_start", "TTL_end", "pulse_starts_s", "pulse_ends_s", "linestep_enable", "linestep_power_percent"):
        attrs[f"ScanTTL:{key}"] = "json:" + json.dumps({d: [[0.0, 1.5e-5, 3e-5]] for d in devices})
    for name in lasers:
        attrs.update({f"Laser:{name}:Value": 12.5, f"Laser:{name}:Enabled": False, f"Laser:{name}:ValueUnits": "V",
                      f"Laser:{name}:ValueRangeMin": 0, f"Laser:{name}:ValueRangeMax": 200})
    for axis in "XYZ":
        attrs[f"Positioner:{axis}:{axis}:Position"] = np.float64(0.0)
    attrs.update({"Detector:APD:Model": "APDManager", "Detector:APD:Pixel size": np.array([1.0, 0.1, 0.1]),
                  "Detector:APD:Binning": 1, "Detector:APD:ROI": np.array([0, 0, 200, 200])})
    layout = build_advanced_scan_layouts(
        {"img_dims": [200, 200], "img_axes_phys": ["x", "y"], "pixel_sizes": [0.1, 0.1], "n_linesteps": 2},
        ("APD",), scan_source="ScanControllerAdvanced",
        detector_masks={"APD": [True, True]}, pulse_counts_by_condition={"APD": [1, 1]})["APD"]
    attrs.update({"AcquisitionLayout:schema": ACQUISITION_LAYOUT_SCHEMA,
                  "AcquisitionLayout:json": encode_acquisition_layout(layout),
                  "recording:detector_name": "APD", "recording:completion_outcome": "complete",
                  "acquisition:start_time": "2026-12-01T10:00:00+00:00", "writing": False, "axes": "TYX"})
    with h5py.File(path, "w") as handle:
        data = handle.create_group("APD").create_dataset(
            "data", data=np.random.default_rng(0).integers(0, 1000, (2, 32, 32)).astype(np.uint16))
        for key, value in attrs.items():
            data.attrs[key] = value
    return Path(path)


def _stored_bytes(fmt, receipt):
    """What a save wrote, without pixel chunks whose compression varies per cycle."""
    if fmt == "csv":
        return receipt.files[1].stat().st_size                      # the companion
    if fmt == "zarr":
        return sum(f.stat().st_size for f in Path(receipt.primary).rglob("zarr.json"))
    return receipt.primary.stat().st_size


@pytest.mark.parametrize("fmt,cycles", [("hdf5", 8), ("tiff", 8), ("zarr", 5), ("csv", 5)])
def test_save_and_reload_cycles_grow_linearly_and_keep_the_recording_once(registry, tmp_path, fmt, cycles):
    raw = _realistic_recording(tmp_path / "rec.hdf5")
    expected = _as_read(raw)
    assert 8_000 < len(json.dumps(encode_metadata(expected))) < 20_000          # ~12 KB, as recorded
    carrier = "hdf5" if fmt == "csv" else fmt
    source, primaries, stored, documents = raw, [], [], []
    for cycle in range(cycles):
        extra = (_MEAN,) if fmt == "csv" else ()
        workflow = Workflow("w", [
            Source("raw", path=str(source)),
            Reconstruct("view", "view-only", inputs=["raw"]),
            Process("blur", "filter", {"method": "gaussian", "radius": 1.0}, inputs=["view"]),
            Save("out", input="blur", fmt=carrier),
            *extra, *((Save("csv", input="mean", fmt="csv"),) if extra else ()),
        ])
        with run(workflow, registry=registry, out_dir=tmp_path / str(cycle)) as report:
            receipts = {receipt.fmt: receipt for receipt in report.receipts}
        primaries.append(receipts[carrier].primary)
        stored.append(_stored_bytes(fmt, receipts[fmt]))
        measured = receipts[fmt].primary
        documents.append(len(read_provenance(measured).to_json().encode("utf-8")))
        source = receipts[carrier].primary

    for sizes in (stored, documents):
        increments = [b - a for a, b in zip(sizes, sizes[1:])]
        assert increments[-1] <= 1.5 * increments[1], (fmt, sizes, increments)
        # One cycle adds its own two steps and the intermediate file's own
        # small source record: ~4-7 KB measured. Escaped nesting added
        # 5, 7, 11, 19, 35, 67, 130 KB.
        assert sizes[-1] - sizes[0] <= (cycles - 1) * 10_000, (fmt, sizes)

    final = read_provenance(measured)
    entries = source_metadata(final)
    originals = [entry for entry in entries.values() if entry["path"] == str(raw)]
    assert len(originals) == 1
    original = originals[0]
    _assert_identical(original["attrs"], expected)
    assert original["attrs_verified"] is True
    assert original["via"] == [str(path) for path in reversed(primaries[:-1])]
    # Stored once, unescaped: the key appears once in the whole document.
    assert final.to_json().count("AcquisitionLayout:json") == 1
    assert all(entry["attrs_verified"] is not False for entry in entries.values())
    assert all(entry.get("file_attrs_verified") is not False for entry in entries.values())


def test_json_and_xml_carriers_are_stored_as_structure_and_decode_exactly():
    document = json.dumps({"schema": 1, "graph": {"nodes": {"s": {"source": {"attrs": {"x": {"__bytes__": "00"}}}}}}},
                          ensure_ascii=False)
    encoded = encode_metadata({"provenance": document, "µ": json.dumps({"a": "µ" * 80})})
    assert set(encoded["provenance"]) == {"__json_text__", "ascii"}
    assert encoded["µ"]["ascii"] is True
    xml = ('<?xml version="1.0"?><OME><Image><Description>'
           + document.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
           + "</Description></Image></OME>")
    wrapped = encode_metadata(xml)
    assert set(wrapped) == {"__xml_text__"} and "__json_text__" in wrapped["__xml_text__"]["text"]
    back = decode_metadata(json.loads(json.dumps({"p": encoded["provenance"], "x": wrapped})))
    assert back == {"p": document, "x": xml}
    # Text that a re-dump would not reproduce stays text.
    odd = '{"a":1,  "b": [' + ", ".join(["2"] * 40) + "]}"
    assert encode_metadata(odd) == odd
    # A JSON object holding markers (a Zarr result's provenance) is kept verbatim.
    zarr_like = {"graph": {"nodes": {"s": {"attrs": {"v": {"__ndarray__": [1], "dtype": "<i8", "shape": [1]}}}}}}
    assert encode_metadata(zarr_like) == {"__json__": zarr_like}
    assert decode_metadata(encode_metadata(zarr_like)) == zarr_like


def test_a_longdouble_attribute_gets_a_digest_and_round_trips():
    third, two_thirds = np.longdouble(1) / 3, np.longdouble(2) / 3
    digest = attrs_digest({"x": third})
    assert digest == attrs_digest({"x": np.longdouble(1) / 3})
    assert digest != attrs_digest({"x": two_thirds}) and digest != attrs_digest({"x": float(third)})
    back = decode_metadata(json.loads(json.dumps(encode_metadata({"x": third}))))
    assert type(back["x"]) is np.longdouble and back["x"] == third
    assert attrs_digest(back) == digest


def test_a_series_run_records_every_timepoint_it_read(tmp_path):
    """A ``_series`` run (dev's timelapse stored one source per timepoint):
    the source node holds the bound timepoint's metadata in full, the
    reconstruct node what each other timepoint said differently, and
    ``source_metadata`` gives each timepoint's attributes back."""
    from imswitch.improcess._test._lapse_recordings import record_lapse
    from imswitch.improcess.reconstructors.run import run_reconstruction
    from imswitch.improcess.reconstructors.view_only import ViewOnlyReconstructor
    from imswitch.improcess.workflows.sources import SourceSpec, open_source

    paths = record_lapse(tmp_path / "lapse", 3)
    source = open_source(SourceSpec(path=str(paths[1])))
    result = run_reconstruction(ViewOnlyReconstructor(), source, {"_series": "all"}).result
    validate_graph(graph_of(result))
    [entry] = source_metadata(result).values()
    assert entry["attrs"]["recording:lapse_index"] == 1
    members = entry["series"]
    assert [m["index"] for m in members] == [0, 1, 2]
    for number, member in enumerate(members):
        assert member["used"] and member["attrs"]["recording:lapse_index"] == number
        opened = open_source(SourceSpec(path=str(paths[number])))
        assert attrs_digest(member["attrs"]) == attrs_digest(opened.attrs)
    # The bound timepoint itself differs in nothing.
    node = next(n for n in graph_of(result)["nodes"].values() if n.get("op") == "reconstruct")
    assert node["series"]["members"][1]["attrs_changed"] == {}
    # A run that is not a series has no ``series`` entry.
    plain = run_reconstruction(ViewOnlyReconstructor(), open_source(SourceSpec(path=str(paths[0]))), {}).result
    assert "series" not in next(iter(source_metadata(plain).values()))
