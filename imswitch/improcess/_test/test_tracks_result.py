"""Tracks are a result of their own: validated, a napari Tracks layer, importable, saved with provenance."""

import numpy as np
import pytest

from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.content_summary import describe_result
from imswitch.improcess.model.napari_import import (
    IMPORTABLE_LAYER_TYPES,
    LayerSnapshot,
    NotImportable,
    import_layer,
    snapshot_layer,
)
from imswitch.improcess.model.napari_layers import LAYERABLE_KINDS, result_to_layer_data
from imswitch.improcess.model.provenance import content_digest, graph_of, output_node, record_reconstruction
from imswitch.improcess.model.provenance_io import read_provenance
from imswitch.improcess.model.result import RESULT_KINDS, result_kind
from imswitch.improcess.model.tracks_result import TracksResult

ROWS = np.array([
    [1, 0, 10.0, 20.0],
    [1, 1, 11.0, 21.0],
    [2, 2, 12.0, 22.0],     # daughter of 1
    [3, 2, 14.0, 24.0],     # daughter of 1
    [2, 3, 13.0, 23.0],
])


def _tracks(**overrides):
    kwargs = dict(
        graph={2: [1], 3: [1]},
        properties={"score": np.array([0.1, 0.2, 0.3, 0.4, 0.5]), "label": np.array(list("abcde"), dtype=object)},
        coordinate_scale=[0.5, 0.25], scale_unit="um", time_step=2.0, time_unit="s",
        metadata={"note": "x"},
    )
    kwargs.update(overrides)
    return TracksResult("trk", ROWS, **kwargs)


# -- the result ---------------------------------------------------------------------

def test_the_kind_is_registered_and_the_rows_are_float64():
    result = _tracks()
    assert "tracks" in RESULT_KINDS and result_kind(result) == "tracks"
    assert result.tracks.dtype == np.float64
    assert result.axis_names == ["t", "y", "x"]
    assert result.ndim_spatial == 2 and result.track_ids() == [1, 2, 3]
    assert (result.n_tracks, result.n_points) == (3, 5)


def test_3d_tracks_default_to_t_z_y_x():
    rows = np.column_stack([ROWS[:, :2], np.zeros(5), ROWS[:, 2:]])
    result = TracksResult("t3", rows)
    assert result.axis_names == ["t", "z", "y", "x"] and result.ndim_spatial == 3
    assert result.coordinate_scale == [1.0, 1.0, 1.0]


@pytest.mark.parametrize("bad,match", [
    (np.zeros(4), "must be"),
    (np.zeros((3, 3)), "4 or 5 columns"),
    (np.zeros((3, 6)), "4 or 5 columns"),
    (np.array([[1, 0, np.nan, 2.0]]), "finite"),
    (np.array([[1, np.inf, 1.0, 2.0]]), "finite"),
    (np.array([[1.5, 0, 1.0, 2.0]]), "track_id must be integer"),
    (np.array([[1, 0.5, 1.0, 2.0]]), "t must be integer"),
])
def test_bad_rows_are_refused(bad, match):
    with pytest.raises(ValueError, match=match):
        TracksResult("bad", bad)


def test_the_graph_must_name_known_tracks_with_integer_ids():
    with pytest.raises(ValueError, match="track 9"):
        _tracks(graph={2: [9]})
    with pytest.raises(ValueError, match="track 9"):
        _tracks(graph={9: [1]})
    with pytest.raises(ValueError, match="integer"):
        _tracks(graph={"a": [1]})
    with pytest.raises(ValueError, match="integer"):
        _tracks(graph={2: [1.5]})
    with pytest.raises(ValueError, match="list of parent"):
        _tracks(graph={2: "1"})
    assert _tracks(graph={2: 1}).graph == {2: [1]}      # a bare parent id, as napari and ultrack write it
    assert _tracks(graph=None).graph == {}


def test_other_arguments_are_checked():
    with pytest.raises(ValueError, match="one value per row"):
        _tracks(properties={"p": np.arange(3)})
    with pytest.raises(ValueError, match="axis_names"):
        _tracks(axis_names=["y", "x"])
    with pytest.raises(ValueError, match="coordinate_scale"):
        _tracks(coordinate_scale=[1.0])
    with pytest.raises(ValueError, match="time_step"):
        _tracks(time_step=0)


def test_the_one_line_summary_counts_divisions():
    result = _tracks()
    assert result.summary_text() == "3 tracks, 5 points, 1 division"
    line = describe_result(result).line
    assert line == "tracks · 3 tracks, 5 points, 1 division"
    assert _tracks(graph={}).summary_text() == "3 tracks, 5 points, 0 divisions"
    assert "1 merge" in _tracks(graph={3: [1, 2]}).summary_text()


def test_table_views_and_digest_payload():
    result = _tracks()
    assert result.table_columns() == ["track_id", "t", "y", "x", "score", "label"]
    assert result.table_records()[2] == {"track_id": 2, "t": 2.0, "y": 12.0, "x": 22.0,
                                         "score": pytest.approx(0.3), "label": "c"}
    assert result.digest_payload() is result.tracks
    assert content_digest(result) == content_digest(_tracks(graph={}))
    moved = TracksResult("m", ROWS + np.array([0, 0, 1, 0]))
    assert content_digest(moved) != content_digest(result)


# -- napari layer -----------------------------------------------------------------------

def test_the_result_is_one_napari_tracks_layer():
    assert "tracks" in LAYERABLE_KINDS
    layers = result_to_layer_data(_tracks(), session_uid="s1")
    assert len(layers) == 1
    data, kwargs, layer_type = layers[0]
    assert layer_type == "tracks"
    np.testing.assert_array_equal(data, ROWS)
    assert kwargs["scale"] == (2.0, 0.5, 0.25)
    assert kwargs["units"] == ("second", "micrometer", "micrometer")
    assert kwargs["graph"] == {2: [1], 3: [1]}
    assert set(kwargs["properties"]) == {"score", "label"}
    meta = kwargs["metadata"]
    assert meta["endpoint_session_uid"] == "s1" and meta["result_kind"] == "tracks"
    assert meta["result_uid"] and meta["coordinate_space_uid"]


def test_unknown_time_step_scales_time_by_one_and_pixels_add_no_units():
    _data, kwargs, _ = result_to_layer_data(TracksResult("t", ROWS))[0]
    assert kwargs["scale"] == (1.0, 1.0, 1.0)
    assert "units" not in kwargs and "graph" not in kwargs and "properties" not in kwargs


def test_the_layer_carries_the_provenance_graph():
    result = _with_provenance(_tracks())
    assert result_to_layer_data(result)[0][1]["metadata"]["provenance"] == graph_of(result)


# -- import -------------------------------------------------------------------------------

def _snap(**overrides):
    fields = dict(
        name="Tracks", layer_type="tracks", data=ROWS.copy(), ndim=3,
        scale=(2.0, 0.5, 0.25), translate=(0.0, 0.0, 0.0),
        rotate=np.eye(3), shear=np.zeros(2), affine=np.eye(4),
        metadata={}, properties={"score": np.arange(5.0), "track_id": ROWS[:, 0]},
        units=("second", "micrometer", "micrometer"), graph={2: [1], 3: [1]},
    )
    fields.update(overrides)
    return LayerSnapshot(**fields)


def _source():
    return ArrayProcessingResult("recon", np.zeros((4, 8, 8), np.float32), ["T", "Y", "X"],
                                 axis_scales=[2.0, 0.25, 0.25], scale_unit="um")


def test_a_tracks_layer_becomes_a_tracks_result_with_provenance():
    assert "tracks" in IMPORTABLE_LAYER_TYPES
    imported = import_layer(_snap(), _source(), plugin_name="ultrack", widget_name="Track")
    result = imported.result
    assert isinstance(result, TracksResult) and imported.grid == "n/a"
    np.testing.assert_array_equal(result.tracks, ROWS)
    assert result.graph == {2: [1], 3: [1]}
    assert list(result.properties) == ["score"]            # track_id is column 0, not a property
    assert result.coordinate_scale == [0.5, 0.25] and result.scale_unit == "um"
    assert result.time_step == 2.0 and result.time_unit == "s"
    node = output_node(result)
    assert node["op"] == "external-import" and node["layer_type"] == "tracks"
    assert node["plugin_name"] == "ultrack" and node["tool"] == "napari"
    assert node["details"]["data_digest"] == content_digest(result)
    assert "layer_transform" not in node["details"]


def test_a_translated_layer_has_its_shift_folded_in_and_recorded():
    imported = import_layer(_snap(translate=(0.0, 5.0, 1.0)), None, plugin_name="p")
    np.testing.assert_allclose(imported.result.tracks[:, 2:], ROWS[:, 2:] + np.array([10.0, 4.0]))
    node = output_node(imported.result)
    assert node["details"]["layer_transform"]["translate"] == [0.0, 5.0, 1.0]
    assert imported.result.metadata["transform_baked"]["translate"] == [0.0, 5.0, 1.0]


def test_a_rotated_layer_and_a_bad_layer_are_refused():
    with pytest.raises(NotImportable, match="rotated"):
        import_layer(_snap(rotate=np.array([[1.0, 0, 0], [0, 0, -1], [0, 1, 0]])), None, plugin_name="p")
    with pytest.raises(NotImportable, match="not a valid set of tracks"):
        import_layer(_snap(graph={2: [99]}), None, plugin_name="p")
    with pytest.raises(NotImportable, match="N, 4"):
        import_layer(_snap(data=np.zeros((3, 3))), None, plugin_name="p")


def test_without_units_time_is_in_frames():
    imported = import_layer(_snap(units=None, scale=(1.0, 1.0, 1.0)), None, plugin_name="p")
    assert imported.result.time_step is None and imported.result.time_unit == "frame"
    assert imported.result.scale_unit == "px"


class _FakeTracks:
    """The attributes snapshot_layer reads from a napari Tracks layer."""

    def __init__(self):
        self.name = "Tracks"
        self.data = ROWS
        self.ndim = 3
        self.scale = np.array([1.0, 1.0, 1.0])
        self.translate = np.zeros(3)
        self.rotate = np.eye(3)
        self.shear = np.zeros(2)
        self.affine = type("A", (), {"affine_matrix": np.eye(4)})()
        self.metadata = {}
        self.properties = {"score": np.arange(5.0)}
        self.units = None
        self.graph = {2: [1]}


class Tracks(_FakeTracks):
    pass


def test_snapshot_reads_the_graph_of_a_tracks_layer():
    snap = snapshot_layer(Tracks())
    assert snap.layer_type == "tracks" and snap.graph == {2: [1]}
    assert import_layer(snap, None, plugin_name="p").result.graph == {2: [1]}


def test_a_layer_made_from_a_result_imports_back_equal():
    original = _tracks()
    data, kwargs, _ = result_to_layer_data(original)[0]
    snap = LayerSnapshot(
        name=kwargs["name"], layer_type="tracks", data=data, ndim=3, scale=kwargs["scale"],
        translate=(0.0,) * 3, rotate=np.eye(3), shear=np.zeros(2), affine=np.eye(4),
        metadata=kwargs["metadata"], properties=kwargs["properties"], units=kwargs["units"],
        graph=kwargs["graph"],
    )
    back = import_layer(snap, None, plugin_name="p").result
    np.testing.assert_array_equal(back.tracks, original.tracks)
    assert (back.graph, back.coordinate_scale, back.scale_unit, back.time_step, back.time_unit) == (
        original.graph, original.coordinate_scale, original.scale_unit, original.time_step, original.time_unit)
    assert back.axis_names == original.axis_names


# -- save and load ----------------------------------------------------------------------------

class _Recon:
    id = "t.track"
    name = "Track"


def _with_provenance(result):
    source = type("S", (), {"name": "raw", "dataPath": "", "datasetName": "data", "attrs": {},
                            "data_handle": np.zeros((2, 2))})()
    record_reconstruction(result, _Recon(), {"k": 1}, source)
    return result


@pytest.mark.parametrize("fmt,suffix", [("hdf5", ".h5"), ("zarr", ".zarr"), ("csv", ".csv")])
def test_save_and_load_round_trip_with_provenance(fmt, suffix, tmp_path):
    original = _with_provenance(_tracks())
    receipt = original.save(tmp_path / f"trk{suffix}", fmt)
    on_disk = sorted(p.name for p in tmp_path.iterdir())
    assert sorted(p.name for p in receipt.files) == on_disk

    document = read_provenance(receipt.primary)
    assert document.graph is not None and document.graph["nodes"] == graph_of(original)["nodes"]
    assert document.artifact["result_uid"] == original.result_uid

    loaded = TracksResult.load(receipt.primary)
    np.testing.assert_array_equal(loaded.tracks, original.tracks)
    assert loaded.graph == original.graph
    assert loaded.coordinate_scale == original.coordinate_scale
    assert (loaded.scale_unit, loaded.time_step, loaded.time_unit) == ("um", 2.0, "s")
    assert loaded.axis_names == original.axis_names and loaded.name == "trk"
    assert set(loaded.properties) == {"score", "label"}
    np.testing.assert_array_equal(loaded.properties["score"], original.properties["score"])
    assert list(loaded.properties["label"]) == list("abcde")
    assert loaded.metadata["note"] == "x"
    assert graph_of(loaded)["nodes"] == graph_of(original)["nodes"]
    assert loaded.result_uid == original.result_uid
    assert content_digest(loaded) == content_digest(original)


def test_a_float_that_is_not_short_survives_csv_exactly(tmp_path):
    rows = np.array([[1, 0, 0.1 + 0.2, 1 / 3], [1, 1, 2.0, 3.0]])
    original = TracksResult("f", rows, time_step=None)
    receipt = original.save(tmp_path / "f.csv", "csv")
    np.testing.assert_array_equal(TracksResult.load(receipt.primary).tracks, rows)
    assert TracksResult.load(receipt.primary).time_step is None


def test_other_formats_are_refused_and_a_csv_without_its_sidecar_is_an_error(tmp_path):
    from imswitch.improcess.model.save_protocol import UnsupportedSaveFormat

    with pytest.raises(UnsupportedSaveFormat):
        _tracks().save(tmp_path / "x.ome.tif", "tiff")
    receipt = _tracks().save(tmp_path / "x.csv", "csv")
    (tmp_path / "x.tracks.json").unlink()
    with pytest.raises(ValueError, match="sidecar|tracks.json"):
        TracksResult.load(receipt.primary)


@pytest.mark.parametrize("fmt,suffix", [("hdf5", ".h5"), ("zarr", ".zarr")])
def test_a_saved_tracks_file_reopens_as_tracks_in_the_app(fmt, suffix, tmp_path):
    from imswitch.improcess.model.saved_result import load_saved_result

    original = _with_provenance(_tracks())
    receipt = original.save(tmp_path / f"trk{suffix}", fmt)
    loaded = load_saved_result(receipt.primary)
    assert type(loaded) is TracksResult
    np.testing.assert_array_equal(loaded.tracks, original.tracks)
    assert loaded.graph == original.graph and loaded.result_uid == original.result_uid
