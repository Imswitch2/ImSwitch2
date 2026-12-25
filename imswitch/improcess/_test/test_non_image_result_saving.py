"""A result that is not an image saves as HDF5 and as Zarr, with the same
content in both, and reopens as the kind of result it was."""
import math
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from imswitch.improcess.model import EventResult, PointsResult, ValueResult
from imswitch.improcess.model.container_io import (
    open_container, read_marker, read_plots, read_table, write_plots, write_table,
)
from imswitch.improcess.model.curve_result import CurveResult
from imswitch.improcess.model.measurement_result import MeasurementResult
from imswitch.improcess.model.plotting import PlotPayload, PlotSeries
from imswitch.improcess.model.points_table_result import PointsTableResult
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.model.save_protocol import (
    UnsupportedSaveFormat, dialog_filter, format_for_result, resolve_save_target,
    save_choices_for, save_suffix, supported_formats,
)
from imswitch.improcess.model.saved_result import load_saved_non_image_result, load_saved_result

CONTAINERS = [("hdf5", ".h5"), ("zarr", ".zarr")]


def _points():
    return PointsResult(
        "spots", [[1.0, 2.0], [3.0, 4.5]], frame="detector:Camera", frame_index=7,
        properties={"area": [10, 20], "label": ["a", "bé"]},
        coordinate_scale=[0.1, 0.1], scale_unit="um", metadata={"note": "kept"},
    )


def _measurement():
    x = np.linspace(0.0, 1.0, 5)
    return MeasurementResult(
        "decay",
        plots=[PlotPayload("Decay", "t (s)", "counts", [
            PlotSeries("raw", x ** 2, x),
            PlotSeries("fit", x * 2.0, None, "scatter", {"pen": "r"}),
        ], {"tau_s": 1.5, "window": [0, 4]})],
        records=[{"tau_s": 1.5, "model": "exp", "ok": True},
                 {"tau_s": None, "model": "biexp", "ok": False}],
        arrays={"residuals": np.arange(6.0).reshape(2, 3)},
        metadata={"source": "roi 1"},
    )


# --------------------------------------------------------------------------
# the container
# --------------------------------------------------------------------------

@pytest.mark.parametrize("fmt, suffix", CONTAINERS)
def test_a_container_holds_arrays_text_groups_and_attributes_alike(tmp_path, fmt, suffix):
    path = tmp_path / f"c{suffix}"
    with open_container(path, fmt, "w") as root:
        root.write("numbers", np.arange(6, dtype=np.float32).reshape(2, 3))
        root.write("text", ["a", "bé", ""])
        root.write("empty", np.zeros((0, 2)))
        child = root.group("child")
        child.set_attrs({
            "scalar": 3, "ratio": 0.5, "flag": True, "name": "é", "nothing": None,
            "numbers": [1, 2.5], "names": ["y", "x"], "nested": {"a": [1, {"b": 2}]},
            "not_a_number": math.nan, "unbounded": -math.inf,
        })

    with open_container(path, fmt, "r") as root:
        assert root.array_names() == ["empty", "numbers", "text"]
        assert root.group_names() == ["child"]
        assert root.read("numbers").dtype == np.float32 and root.read("numbers").shape == (2, 3)
        assert root.read("text").tolist() == ["a", "bé", ""]
        assert root.read("empty").shape == (0, 2)
        child = root["child"]
        assert child.attr("scalar") == 3 and child.attr("ratio") == 0.5
        assert child.attr("flag") is True and child.attr("name") == "é"
        assert "nothing" not in child.attr_names()
        assert child.json_attr("numbers") == [1, 2.5]
        assert child.json_attr("names") == ["y", "x"]
        assert child.json_attr("nested") == {"a": [1, {"b": 2}]}
        assert math.isnan(child.attr("not_a_number")) and child.attr("unbounded") == -math.inf


@pytest.mark.parametrize("fmt, suffix", CONTAINERS)
def test_a_table_reads_back_with_its_columns_types_and_order(tmp_path, fmt, suffix):
    path = tmp_path / f"t{suffix}"
    records = [
        {"n": 1, "value": 1.5, "name": "a", "ok": True, "per/unit": 2.0, "bounds": [0, 1]},
        {"n": 2, "value": None, "name": None, "ok": False, "per/unit": 3.0, "bounds": [2, 3]},
    ]
    columns = ["n", "value", "name", "ok", "per/unit", "bounds"]
    with open_container(path, fmt, "w") as root:
        write_table(root.group("table"), columns, records)

    with open_container(path, fmt, "r") as root:
        table = root["table"]
        # A column whose name cannot be a node name still gets an array.
        assert "per_unit" in table.array_names()
        assert table.read("n").dtype == np.int64 and table.read("ok").dtype == bool
        read_columns, rows = read_table(table)
    assert read_columns == columns
    assert rows[0] == {"n": 1, "value": 1.5, "name": "a", "ok": True, "per/unit": 2.0,
                       "bounds": "[0, 1]"}
    assert math.isnan(rows[1]["value"]) and rows[1]["name"] == ""


@pytest.mark.parametrize("fmt, suffix", CONTAINERS)
def test_plots_read_back_as_the_graphs_that_were_drawn(tmp_path, fmt, suffix):
    path = tmp_path / f"p{suffix}"
    original = _measurement().plot_payloads()
    with open_container(path, fmt, "w") as root:
        write_plots(root.group("plots"), original)
    with open_container(path, fmt, "r") as root:
        restored = read_plots(root["plots"])

    assert len(restored) == 1
    plot = restored[0]
    assert (plot.title, plot.x_label, plot.y_label) == ("Decay", "t (s)", "counts")
    assert plot.metadata == {"tau_s": 1.5, "window": [0, 4]}
    raw, fit = plot.series
    np.testing.assert_array_equal(raw.x, original[0].series[0].x)
    np.testing.assert_array_equal(raw.y, original[0].series[0].y)
    # No x was given, so none is invented: it is still drawn against the index.
    assert fit.x is None and fit.kind == "scatter" and fit.style == {"pen": "r"}


# --------------------------------------------------------------------------
# every non-image result type
# --------------------------------------------------------------------------

def _tree(path, fmt):
    """Every array of a file with its shape, and every group: the layout."""
    out = {}

    def walk(node, prefix):
        for name in node.array_names():
            out[prefix + name] = tuple(node.read(name).shape)
        for name in node.group_names():
            out[prefix + name + "/"] = None
            walk(node[name], prefix + name + "/")

    with open_container(path, fmt, "r") as root:
        walk(root, "")
    return out


@pytest.mark.parametrize("make", [
    _points,
    lambda: PointsTableResult("table", np.zeros((3, 2)), properties={"v": [1.0, 2.0, 3.0]}),
    lambda: PointsResult("none", []),
    lambda: ValueResult("focus", 3.5, unit="um"),
    lambda: EventResult("detected", True, payload={"x": 1.5, "roi": [1, 2]}),
    _measurement,
], ids=["points", "table", "no-points", "value", "event", "measurement"])
def test_hdf5_and_zarr_hold_the_same_tree(tmp_path, make):
    result = make()
    result.save(tmp_path / "r.h5", "hdf5")
    result.save(tmp_path / "r.zarr", "zarr")

    assert _tree(tmp_path / "r.h5", "hdf5") == _tree(tmp_path / "r.zarr", "zarr")
    for fmt, suffix in CONTAINERS:
        with open_container(tmp_path / f"r{suffix}", fmt, "r") as root:
            marker = read_marker(root)
            assert marker["type"] == type(result).__name__ and marker["kind"] == result.kind
            assert root.attr("provenance")          # the provenance document rides along


@pytest.mark.parametrize("fmt, suffix", CONTAINERS)
def test_points_reopen_as_points_in_their_frame(tmp_path, fmt, suffix):
    points = _points()
    points.save(tmp_path / f"p{suffix}", fmt)

    back = load_saved_result(tmp_path / f"p{suffix}")

    assert type(back) is PointsResult and back.kind == "points" and back.name == "spots"
    assert back.frame == "detector:Camera" and back.frame_index == 7
    np.testing.assert_array_equal(back.coordinates, points.coordinates)
    assert back.axis_names == ["y", "x"] and back.coordinate_scale == [0.1, 0.1]
    assert back.scale_unit == "um" and back.metadata["note"] == "kept"
    assert back.properties["area"].tolist() == [10, 20]
    assert back.properties["label"].tolist() == ["a", "bé"]
    assert back.result_uid == points.result_uid and back.dataset_uid == points.dataset_uid
    assert back._session_restored and back._session_saved_path.endswith(suffix)


@pytest.mark.parametrize("fmt, suffix", CONTAINERS)
def test_a_value_and_an_event_reopen_as_themselves(tmp_path, fmt, suffix):
    ValueResult("focus", 3.5, unit="um", metadata={"plane": 2}).save(tmp_path / f"v{suffix}", fmt)
    EventResult("detected", True, payload={"x": 1.5, "roi": [1, 2]}).save(tmp_path / f"e{suffix}", fmt)
    EventResult("quiet", False).save(tmp_path / f"q{suffix}", fmt)

    value = load_saved_result(tmp_path / f"v{suffix}")
    event = load_saved_result(tmp_path / f"e{suffix}")
    quiet = load_saved_result(tmp_path / f"q{suffix}")

    assert type(value) is ValueResult and value.value == 3.5 and value.unit == "um"
    assert value.metadata["plane"] == 2
    assert type(event) is EventResult and event.fired and event.payload == {"x": 1.5, "roi": [1, 2]}
    assert type(quiet) is EventResult and not quiet.fired and quiet.payload == {}
    # The answer is readable without any table code.
    with open_container(tmp_path / f"v{suffix}", fmt, "r") as root:
        assert root.attr("value") == 3.5 and root.attr("unit") == "um"
        assert read_table(root["table"]) == (["value", "unit"], [{"value": 3.5, "unit": "um"}])


@pytest.mark.parametrize("fmt, suffix", CONTAINERS)
def test_a_curve_reopens_as_a_curve_not_as_an_image(tmp_path, fmt, suffix):
    curve = CurveResult("mean", np.array([1.0, 2.0, 4.0], dtype=np.float32), ["T"],
                        axis_scales=[0.5], scale_unit="um")
    curve.save(tmp_path / f"c{suffix}", fmt)

    back = load_saved_result(tmp_path / f"c{suffix}")

    assert type(back) is CurveResult and back.kind == "curve" and back.name == "mean"
    assert isinstance(back.data, np.ndarray) and back.data.tolist() == [1.0, 2.0, 4.0]
    assert back.axis_labels == ["T"] and back.x_values.tolist() == [0.0, 0.5, 1.0]
    assert back.result_uid == curve.result_uid
    assert not hasattr(back, "_session_backing_data_obj")   # read whole: no file kept open


@pytest.mark.parametrize("fmt, suffix", CONTAINERS)
def test_a_measurement_keeps_its_graphs_table_and_arrays(tmp_path, fmt, suffix):
    measurement = _measurement()
    measurement.save(tmp_path / f"m{suffix}", fmt)

    back = load_saved_result(tmp_path / f"m{suffix}")

    assert type(back) is MeasurementResult and back.kind == "curve" and back.name == "decay"
    assert [series.name for series in back.plot_payloads()[0].series] == ["raw", "fit"]
    assert back.table_columns() == ["tau_s", "model", "ok"]
    assert back.table_records()[0] == {"tau_s": 1.5, "model": "exp", "ok": True}
    np.testing.assert_array_equal(back.arrays["residuals"], measurement.arrays["residuals"])
    assert back.metadata["source"] == "roi 1"
    assert back.list_summary() == "1 graph, 2 rows, 1 array"


def test_a_measurement_without_a_table_writes_its_curves_as_csv(tmp_path):
    x = np.array([0.0, 1.0, 2.0])
    result = MeasurementResult("profiles", plots=[PlotPayload("Profile", "x (um)", "", [
        PlotSeries("a", x * 2, x), PlotSeries("b", np.array([5.0, 6.0])),
    ])])

    receipt = result.save(tmp_path / "profiles.csv", "csv")

    lines = (tmp_path / "profiles.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "a x [x (um)],a,b x [x (um)],b"
    assert lines[1:] == ["0.0,0.0,0.0,5.0", "1.0,2.0,1.0,6.0", "2.0,4.0,,"]
    assert [path.name for path in receipt.files] == ["profiles.csv", "profiles.provenance.json"]


def test_an_analysis_result_reopens_with_its_curve_and_its_numbers(tmp_path):
    from imswitch.improcess.analysis.colocalization import colocalization_batch
    from imswitch.improcess.analysis.frc import single_image_frc
    from imswitch.improcess.processors.colocalization.result import ColocalizationResult
    from imswitch.improcess.processors.frc import FRCResult

    rng = np.random.default_rng(1)
    image = rng.random((32, 32))
    frc = FRCResult("frc", single_image_frc(image, pixel_size=0.1), params={"window": "hann"})
    a = np.arange(25, dtype=float).reshape(5, 5)
    coloc = ColocalizationResult("coloc", colocalization_batch(a, a.copy()), params={"compare_axis": "C"})

    for result in (frc, coloc):
        result.save(tmp_path / f"{result.name}.h5", "hdf5")
        result.save(tmp_path / f"{result.name}.zarr", "zarr")
        assert _tree(tmp_path / f"{result.name}.h5", "hdf5") == \
            _tree(tmp_path / f"{result.name}.zarr", "zarr")
        for suffix in (".h5", ".zarr"):
            back = load_saved_result(tmp_path / f"{result.name}{suffix}")
            assert type(back) is MeasurementResult and back.kind == result.kind
            assert back.name == result.name
            assert [p.title for p in back.plot_payloads()] == [p.title for p in result.plot_payloads()]
            assert back.table_columns() == result.table_columns()
            assert len(back.table_records()) == len(result.table_records())

    # The layout the HDF5 file has always had is still there.
    with h5py.File(tmp_path / "frc.h5", "r") as h5:
        assert {"frequency", "frc", "threshold"} <= set(h5)
        assert h5.attrs["window"] == "hann" and "resolution" in h5.attrs
    with h5py.File(tmp_path / "coloc.h5", "r") as h5:
        assert h5.attrs["region_count"] == 1 and h5["records"]["pearson"][0] == pytest.approx(1.0)


def test_a_points_file_written_before_the_marker_still_reopens(tmp_path):
    """The layout 0.4.0 wrote: byte strings, JSON attributes, no marker."""
    path = tmp_path / "old.h5"
    with h5py.File(path, "w") as handle:
        handle.create_dataset("coordinates", data=np.array([[1.0, 2.0], [3.0, 4.0]]))
        group = handle.create_group("properties")
        group.create_dataset("area", data=np.array([10, 20]))
        group.create_dataset("label", data=np.array(["a", "b"]).astype("S"))
        handle.attrs["axis_names"] = '["y", "x"]'
        handle.attrs["coordinate_scale"] = "[1.0, 1.0]"
        handle.attrs["scale_unit"] = "px"
        handle.attrs["metadata"] = '{"frame": "detector:Camera"}'

    back = load_saved_result(path)

    assert type(back) is PointsResult and back.frame == "detector:Camera"
    assert back.coordinates.tolist() == [[1.0, 2.0], [3.0, 4.0]]
    assert back.properties["label"].tolist() == ["a", "b"] and back.name == "old"


def test_every_result_type_that_is_not_an_image_saves_as_hdf5_and_zarr():
    """A result type that cannot be a TIFF must not be left with CSV alone.

    Localization tables are the SMLM work's to extend (their HDF5 is the
    format napari-storm and Picasso read); they are the one known exception.
    """
    import importlib
    import pkgutil

    import imswitch.improcess.processors as processors
    import imswitch.improcess.reconstructors as reconstructors
    from imswitch.improcess.model.localization_result import LocalizationResult

    for package in (processors, reconstructors):
        for module in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
            if "._test" in module.name or module.name.rsplit(".", 1)[-1] in ("widget", "__main__"):
                continue
            try:
                importlib.import_module(module.name)
            except ImportError:
                continue        # an optional dependency that is not installed

    def subclasses(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from subclasses(sub)

    missing = {}
    for cls in set(subclasses(ProcessingResult)):
        if not cls.__module__.startswith("imswitch.") or issubclass(cls, LocalizationResult):
            continue
        formats = supported_formats(cls)
        if "tiff" in formats or "imagej" in formats:
            continue
        lacking = {"hdf5", "zarr"} - set(formats)
        if lacking:
            missing[cls.__name__] = sorted(lacking)
    assert not missing, f"non-image result types without a container format: {missing}"


# --------------------------------------------------------------------------
# choosing a format for a result
# --------------------------------------------------------------------------

def test_the_save_dialog_offers_what_the_result_can_be_written_as():
    from imswitch.improcess.model.array_result import ArrayProcessingResult

    image = ArrayProcessingResult("img", np.zeros((4, 4)), ["Y", "X"])
    assert dialog_filter(save_choices_for(image)) == \
        "OME-TIFF (*.ome.tif);;HDF5 (*.h5);;OME-Zarr (*.ome.zarr)"
    # Not an image: HDF5 first (it holds everything), and Zarr without the
    # ``.ome`` that promises an OME-NGFF image.
    for result in (_points(), ValueResult("v", 1.0), _measurement(),
                   CurveResult("c", np.arange(3.0))):
        assert dialog_filter(save_choices_for(result)) == \
            "HDF5 (*.h5);;Zarr (*.zarr);;CSV (*.csv)"


def test_the_picked_entry_decides_the_format_and_a_bare_name_gets_a_suffix(tmp_path):
    points = _points()

    assert resolve_save_target(points, tmp_path / "a", "Zarr (*.zarr)") == \
        (tmp_path / "a.zarr", "zarr")
    assert resolve_save_target(points, tmp_path / "a.csv") == (tmp_path / "a.csv", "csv")
    assert resolve_save_target(points, tmp_path / "a.hdf5") == (tmp_path / "a.hdf5", "hdf5")
    # No entry reported and no suffix this result has a format for: its default.
    assert resolve_save_target(points, tmp_path / "a") == (tmp_path / "a.h5", "hdf5")
    assert resolve_save_target(points, tmp_path / "a.tif") == (tmp_path / "a.tif.h5", "hdf5")


def test_a_preferred_format_falls_back_to_a_container_that_keeps_everything():
    points = _points()
    assert format_for_result(points, "tiff") == "hdf5"
    assert format_for_result(points, "zarr") == "zarr"
    assert format_for_result(points, "csv") == "csv"
    assert format_for_result(SimpleNamespace(supported_formats=("csv", "picasso")), "tiff") == "csv"
    assert save_suffix(points, "zarr") == ".zarr"
    with pytest.raises(UnsupportedSaveFormat):
        format_for_result(SimpleNamespace(supported_formats=("csv",)), "tiff",
                          among=("tiff", "hdf5", "zarr"))


@pytest.mark.parametrize("session_format, expected", [
    ("tiff", "_spots.h5"), ("hdf5", "_spots.h5"), ("zarr", "_spots.zarr"),
])
def test_a_session_saves_a_result_that_is_not_an_image(tmp_path, session_format, expected):
    from imswitch.improcess.model.session_result_store import SessionResultStore

    session = SimpleNamespace(results_root=tmp_path)
    dataset = SimpleNamespace(primary_path=str(tmp_path / "raw" / "cells.h5"), kind="recording")

    receipt = SessionResultStore(session, save_format=session_format).save(_points(), dataset)

    assert receipt.primary.name == "cells" + expected
    assert type(load_saved_result(receipt.primary)) is PointsResult


@pytest.mark.parametrize("session_format", ["tiff", "hdf5", "zarr"])
def test_a_session_saved_localization_table_reopens_as_localizations(tmp_path, session_format):
    from imswitch.improcess.model.localization_result import LocalizationResult
    from imswitch.improcess.model.localization_schema import localizations_from_columns
    from imswitch.improcess.model.session_result_store import SessionResultStore

    locs = localizations_from_columns({
        "frame": np.arange(5), "x_nm": np.linspace(0, 400, 5), "y_nm": np.linspace(0, 200, 5),
        "photons": np.full(5, 900.0),
    })
    table = LocalizationResult("locs", locs, pixel_size_nm=100.0)
    session = SimpleNamespace(results_root=tmp_path)
    dataset = SimpleNamespace(primary_path=str(tmp_path / "raw" / "cells.h5"), kind="recording")

    receipt = SessionResultStore(session, save_format=session_format).save(table, dataset)
    back = load_saved_result(receipt.primary)

    assert isinstance(back, LocalizationResult)
    assert len(back) == 5
    np.testing.assert_allclose(back.locs["x_nm"], locs["x_nm"])


# --------------------------------------------------------------------------
# a measurement from a Python step
# --------------------------------------------------------------------------

def test_a_python_step_outputs_curves_and_numbers_that_save_and_reopen(tmp_path):
    from imswitch.improcess.model.array_result import ArrayProcessingResult
    from imswitch.improcess.processors.python_step.context import run_script

    stack = ArrayProcessingResult("stack", np.arange(24.0).reshape(6, 2, 2), ["T", "Y", "X"])
    code = (
        "t = np.arange(data.shape[0]) * 0.5\n"
        "mean = data.mean(axis=(1, 2))\n"
        "out = make_measurement({'mean': (t, mean), 'max': data.max(axis=(1, 2))},\n"
        "                       table={'slope': float(np.polyfit(t, mean, 1)[0])},\n"
        "                       x_label='t (s)', residuals=mean - mean.mean())\n"
    )

    results, _printed = run_script(code, [stack], ("out",))
    result = results[0]

    assert type(result) is MeasurementResult and result.kind == "curve"
    plot = result.plot_payloads()[0]
    assert plot.title == result.name and plot.x_label == "t (s)"
    assert [series.name for series in plot.series] == ["mean", "max"]
    assert plot.series[1].x is None
    assert result.table_records() == [{"slope": pytest.approx(8.0)}]

    result.save(tmp_path / "m.zarr", "zarr")
    back = load_saved_result(tmp_path / "m.zarr")
    np.testing.assert_allclose(back.plot_payloads()[0].series[0].y, plot.series[0].y)
    np.testing.assert_allclose(back.arrays["residuals"], result.arrays["residuals"])


def test_a_measurement_that_is_not_curves_says_what_is_wrong():
    from imswitch.improcess.model.array_result import ArrayProcessingResult
    from imswitch.improcess.processors.python_step.context import ScriptError, run_script

    stack = ArrayProcessingResult("stack", np.zeros((3, 2, 2)), ["T", "Y", "X"])
    with pytest.raises(ScriptError, match="curve 'img' must be one-dimensional"):
        run_script("out = make_measurement({'img': data})\n", [stack], ("out",))
    with pytest.raises(ScriptError, match="needs curves, a table or an array"):
        run_script("out = make_measurement()\n", [stack], ("out",))


def test_a_damaged_non_image_file_says_what_it_is(tmp_path):
    path = tmp_path / "p.h5"
    _points().save(path, "hdf5")
    with h5py.File(path, "a") as handle:
        del handle["coordinates"]

    with pytest.raises(ValueError, match="p.h5 is a saved PointsResult result, but could not be read"):
        load_saved_result(path)


def test_points_measured_on_a_session_recording_are_found_again_under_it(tmp_path):
    """Raw file -> view -> threshold -> region properties -> autosave -> a new
    Session over the same folders lists the points under the recording and
    reopens them as points."""
    from imswitch.improcess.controller.ProcessingQueueController import ProcessingQueueController
    from imswitch.improcess.model.processing_session import ProcessingSession
    from imswitch.improcess.model.session_result_store import SessionResultStore
    from imswitch.improcess.processors.regionprops import RegionPropsProcessor
    from imswitch.improcess.processors.run import run_processor
    from imswitch.improcess.processors.threshold import ThresholdProcessor
    from imswitch.improcess.reconstructors.run import run_reconstruction
    from imswitch.improcess.reconstructors.view_only.reconstructor import ViewOnlyReconstructor

    class _Logger:
        def __getattr__(self, _name):
            return lambda *args, **kwargs: None

    raw = tmp_path / "raw"
    raw.mkdir()
    frame = np.zeros((32, 32), np.uint16)
    frame[8:14, 8:14] = 500
    frame[20:24, 18:26] = 800
    with h5py.File(raw / "cells.h5", "w") as handle:
        handle.create_dataset("CAM", data=frame).attrs["axes"] = ["Y", "X"]
    session = ProcessingSession(raw, tmp_path / "results")
    session.refresh()
    dataset, = session.datasets
    adapter = SimpleNamespace(_planned_timepoints=ProcessingQueueController._planned_timepoints,
                              _source_kind=ProcessingQueueController._source_kind)
    source, = ProcessingQueueController._data_objs_for_source(adapter, dataset)
    reconstructor = ViewOnlyReconstructor()
    image = run_reconstruction(reconstructor, source, type(reconstructor).default_params()).result
    (labels,), failures = run_processor(ThresholdProcessor(), [image], {"method": "otsu"}, _Logger())
    assert failures == []
    (points,), failures = run_processor(
        RegionPropsProcessor(), [labels, image], {"frame": "detector:CAM"}, _Logger()
    )
    assert failures == [] and points.kind == "points" and points.count == 2

    # The Session saves OME-TIFF; points cannot be one, and are not dropped.
    receipt = SessionResultStore(session, save_format="tiff").save(points, dataset)

    assert receipt.fmt == "hdf5" and receipt.primary.suffix == ".h5"
    reopened = ProcessingSession(raw, session.results_root)
    reopened.refresh()
    saved, = reopened.dataset_by_id(dataset.id).saved_reconstructions
    assert Path(saved.path) == receipt.primary
    back = load_saved_result(saved.path)
    assert type(back) is PointsResult and back.frame == "detector:CAM" and back.count == 2
    np.testing.assert_allclose(back.coordinates, points.coordinates)
    assert set(points.properties) == set(back.properties)


# --------------------------------------------------------------------------
# the ordinary open path (File > Open, Quick load, a dropped file)
# --------------------------------------------------------------------------

def _fileIO():
    """A FileIOController with only what ``_loadFromPath`` touches before it
    reaches the image loader (as test_smlm_import_wiring.py builds it)."""
    from imswitch.improcess.controller.FileIOController import FileIOController

    instance = FileIOController.__new__(FileIOController)
    published, said, errors = [], [], []
    instance._main = SimpleNamespace(
        reconstructionController=SimpleNamespace(
            resultProduced=lambda result, name: published.append((result, name))),
        _currentDataObj=None, _activeReconstructor=None,
    )
    instance._logger = SimpleNamespace(
        debug=lambda *a, **k: None, info=lambda *a, **k: None,
        warning=lambda *a, **k: None, error=lambda *a, **k: errors.append(a[0] if a else ""),
    )
    instance._commChannel = SimpleNamespace(
        sigStatusMessage=SimpleNamespace(emit=said.append))
    return instance, published, said, errors


@pytest.mark.parametrize("fmt, suffix", CONTAINERS)
def test_quick_load_opens_a_saved_result_as_what_it_was(tmp_path, fmt, suffix):
    """Only a Session did: the ordinary loader showed a points file as a
    2-column image of its coordinates and found no image in a measurement."""
    made = {
        "p": _points(),
        "m": _measurement(),
        "v": ValueResult("focus", 3.5, unit="um"),
        "c": CurveResult("mean", np.array([1.0, 2.0, 4.0], dtype=np.float32), ["T"]),
    }
    for stem, result in made.items():
        result.save(tmp_path / f"{stem}{suffix}", fmt)
    controller, published, said, errors = _fileIO()

    for stem, result in made.items():
        outcome = controller._loadFromPath(str(tmp_path / f"{stem}{suffix}"), prefer_as_current=True)
        assert outcome == "current"
        back, name = published[-1]
        assert type(back) is type(result) and back.kind == result.kind and name == result.name
        assert back.result_uid == result.result_uid
        assert back._session_restored                      # on disk already: never autosaved again
        assert said[-1] == f"Opened {stem}{suffix} as a saved {result.kind} result"
    assert len(published) == len(made) and not errors
    np.testing.assert_array_equal(published[0][0].coordinates, made["p"].coordinates)


@pytest.mark.parametrize("fmt, suffix", CONTAINERS)
def test_an_image_or_a_recording_is_left_to_the_image_loader(tmp_path, fmt, suffix):
    from imswitch.improcess.model.array_result import ArrayProcessingResult

    image = ArrayProcessingResult("img", np.arange(12.0).reshape(3, 4), ["Y", "X"])
    image.save(tmp_path / f"i{suffix}", fmt)
    assert load_saved_non_image_result(tmp_path / f"i{suffix}") is None
    with h5py.File(tmp_path / "rec.hdf5", "w") as handle:      # a file with no marker at all
        handle.create_dataset("Camera", data=np.zeros((2, 4, 4), np.uint16))
    assert load_saved_non_image_result(tmp_path / "rec.hdf5") is None
    assert load_saved_non_image_result(tmp_path / "missing.h5") is None
    assert load_saved_non_image_result(tmp_path / "table.csv") is None


def test_quick_load_says_so_when_a_saved_result_is_damaged(tmp_path):
    path = tmp_path / "p.h5"
    _points().save(path, "hdf5")
    with h5py.File(path, "a") as handle:
        del handle["coordinates"]
    controller, published, said, errors = _fileIO()

    assert controller._loadFromPath(str(path)) == "empty"
    assert not published and errors
    assert said[-1].startswith("Could not open p.h5: p.h5 is a saved PointsResult result")
