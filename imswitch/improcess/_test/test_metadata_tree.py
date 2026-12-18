"""Layout-agnostic metadata reading for HDF5 / Zarr / TIFF measurement files."""

import json
import os

import h5py
import numpy as np
import pytest
import tifffile as tiff
import zarr

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.model.metadata_tree import (
    KIND_ARRAY,
    KIND_ATTRIBUTE,
    KIND_ERROR,
    KIND_GROUP,
    KIND_INFO,
    MetadataLimits,
    format_metadata_value,
    metadata_tree_from_container,
    metadata_tree_rows,
    metadata_tree_to_dict,
    read_metadata_tree,
)


def _paths(tree):
    return {node.path for node in tree.iter_nodes()}


def _node(tree, path):
    found = tree.find(path)
    assert found is not None, f"{path!r} not in {sorted(_paths(tree))}"
    return found


# -- HDF5 ---------------------------------------------------------------------


@pytest.fixture
def imswitch_h5(tmp_path):
    """A file laid out like an ImSwitch recording (root/detector/metadata)."""
    path = tmp_path / "rec.h5"
    with h5py.File(path, "w") as file:
        file.attrs["timestamp"] = "2026-08-02T10:00:00"
        file.attrs["rec_mode"] = "snap"
        detector = file.create_group("Camera")
        data = detector.create_dataset("data", data=np.zeros((3, 4, 5), dtype="uint16"))
        data.attrs["detector_name"] = "Camera"
        data.attrs["element_size_um"] = [1.0, 0.082, 0.082]
        metadata = detector.create_group("metadata")
        metadata.attrs["free_key"] = 3
        lasers = metadata.create_group("lasers")
        lasers.attrs["488 Laser"] = 12.5
    return path


def test_hdf5_walk_surfaces_groups_arrays_and_attributes(imswitch_h5):
    tree = read_metadata_tree(imswitch_h5)

    assert _node(tree, "rec_mode").kind == KIND_ATTRIBUTE
    assert _node(tree, "Camera").kind == KIND_GROUP
    assert _node(tree, "Camera/data").kind == KIND_ARRAY
    assert _node(tree, "Camera/data").detail == "(3, 4, 5) uint16"
    assert _node(tree, "Camera/data/detector_name").value == "Camera"
    assert _node(tree, "Camera/metadata/lasers/488 Laser").value == 12.5


def test_hdf5_walk_is_layout_agnostic(tmp_path):
    """A hierarchy nothing in ImSwitch writes still reads out in full."""
    path = tmp_path / "exotic.h5"
    with h5py.File(path, "w") as file:
        deep = file.create_group("a").create_group("b").create_group("c")
        deep.attrs["who"] = "made me"
        deep.create_dataset("payload", data=np.arange(4))

    tree = read_metadata_tree(path)

    assert _node(tree, "a/b/c/who").value == "made me"
    assert _node(tree, "a/b/c/payload").kind == KIND_ARRAY


def test_tree_is_usable_after_the_file_is_closed(imswitch_h5):
    """Values are materialized during the walk, so nothing lazily reopens."""
    tree = read_metadata_tree(imswitch_h5)
    imswitch_h5.unlink()

    assert _node(tree, "Camera/metadata/lasers/488 Laser").value == 12.5


def test_reading_an_open_container_does_not_close_it(imswitch_h5):
    with h5py.File(imswitch_h5, "r") as file:
        tree = metadata_tree_from_container(file, source_path=imswitch_h5)
        assert _node(tree, "Camera/data").kind == KIND_ARRAY
        # Still usable: metadata_tree_from_container never owns the handle.
        assert file["Camera/data"].shape == (3, 4, 5)


# -- Zarr ---------------------------------------------------------------------


def test_zarr_walk_surfaces_groups_arrays_and_attributes(tmp_path):
    # Reuse the production zarr helper so this works on zarr v2 and v3 alike.
    from imswitch.imcontrol.model.managers.RecordingManager import ZarrStorer

    path = tmp_path / "rec.zarr"
    root = zarr.open(str(path), mode="w")
    root.attrs["rec_mode"] = "recording"
    detector = root.create_group("Camera")
    detector.attrs["multiscales"] = [
        {"axes": [{"name": "t"}, {"name": "y"}], "datasets": [{"path": "data"}]}
    ]
    ZarrStorer._create_array(
        detector,
        "data",
        data=np.zeros((2, 3, 4), dtype="uint16"),
        chunks=(1, 3, 4),
    )

    tree = read_metadata_tree(path)

    assert _node(tree, "rec_mode").value == "recording"
    assert _node(tree, "Camera/data").kind == KIND_ARRAY
    assert "uint16" in _node(tree, "Camera/data").detail
    # NGFF metadata is a nested structure, and reads as a hierarchy.
    assert _node(tree, "Camera/multiscales/[0]/axes/[0]/name").value == "t"


# -- TIFF ---------------------------------------------------------------------


def test_ome_tiff_walk_surfaces_series_tags_and_ome_xml(tmp_path):
    path = tmp_path / "rec.ome.tif"
    tiff.imwrite(
        path,
        np.zeros((2, 4, 5), dtype="uint16"),
        metadata={"axes": "TYX", "PhysicalSizeX": 0.082},
    )

    tree = read_metadata_tree(path)
    paths = _paths(tree)

    assert any(path_.endswith("/axes") for path_ in paths)
    assert any("TIFF tags/ImageWidth" in path_ for path_ in paths)
    # The embedded OME-XML is parsed rather than shown as one unreadable line.
    assert any(path_.endswith("OME/Image/Pixels/SizeX") for path_ in paths)


# -- value expansion ----------------------------------------------------------


def test_json_string_attributes_expand_into_children(tmp_path):
    path = tmp_path / "json.h5"
    with h5py.File(path, "w") as file:
        file.attrs["scan"] = json.dumps({"axes": {"X": {"step_um": 0.1}}})

    tree = read_metadata_tree(path)

    assert _node(tree, "scan/axes/X/step_um").value == 0.1
    # The raw string is preserved on the parent node.
    assert "step_um" in _node(tree, "scan").value


def test_flat_scalar_sequences_stay_single_line(tmp_path):
    path = tmp_path / "flat.h5"
    with h5py.File(path, "w") as file:
        file.attrs["axes"] = ["T", "Y", "X"]
        file.attrs["element_size_um"] = [1.0, 0.082, 0.082]

    tree = read_metadata_tree(path)

    assert _node(tree, "axes").children == ()
    assert _node(tree, "element_size_um").children == ()
    assert _node(tree, "element_size_um").display_value() == "[1, 0.082, 0.082]"


def test_format_metadata_value_handles_common_attribute_types():
    assert format_metadata_value(b"bytes") == "bytes"
    assert format_metadata_value(np.float32(0.5)) == "0.5"
    assert format_metadata_value(np.array([1, 2, 3])) == "[1, 2, 3]"
    assert format_metadata_value(True) == "true"
    assert "shape=(100,)" in format_metadata_value(np.arange(100))
    assert format_metadata_value("x" * 50, max_chars=10).startswith("xxxxxxxxxx…")


# -- robustness ---------------------------------------------------------------


def test_unreadable_file_yields_an_error_node_not_an_exception(tmp_path):
    path = tmp_path / "broken.h5"
    path.write_bytes(b"this is not HDF5")

    tree = read_metadata_tree(path)

    assert any(node.kind == KIND_ERROR for node in tree.iter_nodes())


def test_unsupported_extension_yields_an_error_node(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("hello")

    tree = read_metadata_tree(path)

    assert any(node.kind == KIND_ERROR for node in tree.iter_nodes())
    assert _node(tree, "File/path").value == str(path)


def test_limits_truncate_instead_of_hanging(tmp_path):
    path = tmp_path / "wide.h5"
    with h5py.File(path, "w") as file:
        for index in range(40):
            file.attrs[f"key_{index:02d}"] = index

    tree = read_metadata_tree(path, limits=MetadataLimits(max_children=5))

    shown = [node for node in tree.iter_nodes() if node.path.startswith("key_")]
    assert len(shown) == 5
    assert any(node.kind == KIND_INFO and "more" in node.name for node in tree.iter_nodes())


def test_node_budget_stops_the_walk(tmp_path):
    path = tmp_path / "many.h5"
    with h5py.File(path, "w") as file:
        for index in range(50):
            file.create_group(f"g{index:02d}").attrs["i"] = index

    tree = read_metadata_tree(path, limits=MetadataLimits(max_nodes=10))

    assert any(node.kind == KIND_INFO and "stopped" in node.name for node in tree.iter_nodes())


# -- exports ------------------------------------------------------------------


def test_rows_flatten_every_attribute(imswitch_h5):
    rows = metadata_tree_rows(read_metadata_tree(imswitch_h5))
    by_path = {row["path"]: row["value"] for row in rows}

    assert by_path["Camera/metadata/lasers/488 Laser"] == "12.5"
    assert by_path["rec_mode"] == "snap"
    # Groups carry no value of their own and are not tabulated.
    assert "Camera/metadata" not in by_path


def test_tree_serializes_to_json(imswitch_h5):
    payload = metadata_tree_to_dict(read_metadata_tree(imswitch_h5))

    text = json.dumps(payload)  # must not raise on numpy attribute values
    assert "488 Laser" in text


def test_the_provenance_group_lists_readable_labels_including_fiji_steps():
    from imswitch.improcess.model.array_result import ArrayProcessingResult
    from imswitch.improcess.model.metadata_tree import metadata_tree_from_result
    from imswitch.improcess.model import provenance as prov

    shown = ArrayProcessingResult("src", np.zeros((4, 5), np.float32), ["Y", "X"])
    details = {"fiji_history": {"schema": "fiji-history-v1", "steps": [
        {"command": "Gaussian Blur...", "options": "sigma=2", "options_source": "macro",
         "completeness": "recorded", "plugin_jar": None}]}}
    imported = prov.record_import(
        ArrayProcessingResult("in", np.zeros((4, 5), np.float32), ["Y", "X"]), plugin_name="Fiji",
        widget_name=None, layer_name="x", layer_type="image", grid="fresh", source_result=shown,
        tool="fiji", details=details,
    )
    tree = metadata_tree_from_result(imported)
    steps = next(n for n in tree.iter_nodes() if n.path == "/provenance/steps")
    shown_text = json.dumps(metadata_tree_to_dict(tree))
    assert "Fiji: Gaussian Blur... (sigma=2)" in shown_text and "Imported from Fiji" in shown_text
    assert "external-import: " not in shown_text
    assert steps is not None


# -- values ImSwitch's new recording keys use ----------------------------------------


def test_hdf5_attribute_with_the_imswitch_json_prefix_opens_into_a_tree(tmp_path):
    path = tmp_path / "prefixed.h5"
    with h5py.File(path, "w") as file:
        file.attrs["SLM:SLM 1:Patterns"] = '__imswitch_json__:{"main": {"cgh": {"active": false, "target": null}}}'
        file.attrs["SLM:SLM 1:ConfigName"] = "__imswitch_json__:null"
    tree = read_metadata_tree(path)
    assert _node(tree, "SLM:SLM 1:Patterns/main/cgh/active").value is False
    assert _node(tree, "SLM:SLM 1:Patterns/main/cgh/target").value is None
    assert _node(tree, "SLM:SLM 1:ConfigName").children == ()          # null: a leaf, not an error


def test_zarr_collection_shows_its_ome_xml_file_as_a_parsed_tree(tmp_path):
    path = tmp_path / "collection.zarr"
    root = zarr.open_group(str(path), mode="w")
    root.attrs["ome"] = {"version": "0.5", "bioformats2raw.layout": 3}
    root.create_group("APD")
    ome = root.create_group("OME")
    ome.attrs["ome"] = {"version": "0.5", "series": ["APD"]}
    (path / "OME" / "METADATA.ome.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06">'
        '<Image ID="Image:0" Name="APD"><Pixels ID="Pixels:0" SizeX="20"/></Image></OME>', encoding="utf-8")
    tree = read_metadata_tree(path)
    assert _node(tree, "OME/ome/series").value == ["APD"]
    assert _node(tree, "OME/METADATA.ome.xml").value.lstrip().startswith("<?xml")
    assert _node(tree, "OME/METADATA.ome.xml/OME/Image/Name").value == "APD"
    assert "zarr.json" not in {node.name for node in _node(tree, "OME").children}


def test_a_large_zarr_text_file_is_reported_not_read(tmp_path):
    path = tmp_path / "big.zarr"
    root = zarr.open_group(str(path), mode="w")
    root.create_group("OME")
    (path / "OME" / "METADATA.ome.xml").write_text("<OME>" + "x" * (5 * 1024 * 1024) + "</OME>")
    tree = read_metadata_tree(path)
    assert _node(tree, "OME/METADATA.ome.xml").kind == KIND_ERROR


def test_an_ome_tiff_recording_shows_its_map_annotation_keys(tmp_path):
    from imswitch.improcess._test import _summary_recordings as R

    attrs = R.participants_attrs()
    path = R.record(tmp_path / "t.ome.tiff", {"APD": attrs}, fmt="tiff")
    tree = read_metadata_tree(path)
    keys = {node.value for node in tree.iter_nodes() if node.name == "K"}
    assert {"Participants:json", "Laser:405 (ON):Value"} <= keys
    assert _node(tree, "ome_metadata/OME/Image/Name").value == "APD"
