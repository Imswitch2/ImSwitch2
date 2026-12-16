"""File > Save result: the dialog offers what the result can be written as.

The save dialog used to offer OME-TIFF, HDF5 and OME-Zarr for every result
and took the format from the suffix. A localization table refuses all of
OME-TIFF, writes its own layout under ``.hdf5``, and has two ``.csv``
layouts, so the first entry failed and Picasso could not be chosen at all.
These tests pin the replacement: each result names its entries, the entry
picked decides the format, and a failure reaches the user.

The controller is built with stand-ins for the view and main controller (as
in ``test_smlm_import_wiring.py``); no dialog is ever opened.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from imswitch.improcess._test.test_save_protocol import _ALL, _factories
from imswitch.improcess.analysis.smlm_export import export_thunderstorm_csv
from imswitch.improcess.analysis.smlm_import import (
    read_localizations,
    sniff_localization_format,
)
from imswitch.improcess.controller import FileIOController as file_io_module
from imswitch.improcess.controller.FileIOController import FileIOController
from imswitch.improcess.model import save_protocol
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.localization_result import LocalizationResult
from imswitch.improcess.model.localization_schema import localizations_from_columns
from imswitch.improcess.model.result import ProcessingResult
from imswitch.improcess.model.save_protocol import (
    FORMAT_CHOICES,
    UnsupportedSaveFormat,
    choices_for_formats,
    dialog_filter,
    normalize_format,
    resolve_save_target,
    save_choices_for,
)

PICASSO = "Picasso HDF5 (*.hdf5)"
CSV = "CSV (*.csv)"
THUNDERSTORM = "ThunderSTORM CSV (*.csv)"
IMSWITCH_HDF5 = "ImSwitch2 HDF5 (*.h5)"


def _image(name="img"):
    data = np.random.default_rng(0).random((2, 8, 8)).astype(np.float32)
    return ArrayProcessingResult(name, data, ["Z", "Y", "X"],
                                 axis_scales=[0.5, 0.1, 0.1], scale_unit="um")


def _locs(name="locs", count=9, with_z=False, round_psf=True):
    rng = np.random.default_rng(4)
    precision = rng.uniform(4, 30, count)
    columns = {
        "frame": np.arange(count) // 2,
        "x_nm": rng.uniform(0, 5000, count),
        "y_nm": rng.uniform(0, 5000, count),
        "sigma_x_nm": rng.uniform(110, 160, count),
        "photons": rng.uniform(500, 1500, count),
        "lp_x_nm": precision,
        "lp_y_nm": precision,
    }
    columns["sigma_y_nm"] = (
        columns["sigma_x_nm"] if round_psf else rng.uniform(110, 160, count)
    )
    if with_z:
        columns["z_nm"] = rng.uniform(-400, 400, count)
        columns["lp_z_nm"] = rng.uniform(20, 60, count)
    return LocalizationResult(
        name, localizations_from_columns(columns), pixel_size_nm=100.0,
        dims="3D" if with_z else "2D", source_shape=(64, 64),
    )


# -- what each kind is offered ---------------------------------------------


def test_an_image_is_offered_the_three_containers_ome_tiff_first():
    assert dialog_filter(save_choices_for(_image())) == (
        "OME-TIFF (*.ome.tif);;HDF5 (*.h5);;OME-Zarr (*.ome.zarr)"
    )


def test_a_localization_table_is_offered_picasso_first_then_the_tables():
    assert dialog_filter(save_choices_for(_locs())).split(";;") == [
        PICASSO, CSV, THUNDERSTORM, IMSWITCH_HDF5,
    ]


def test_something_only_result_shaped_gets_the_image_containers():
    assert [c.fmt for c in save_choices_for(SimpleNamespace(name="x"))] == [
        "tiff", "hdf5", "zarr",
    ]
    declared = SimpleNamespace(name="x", supported_formats=("csv", "h5"))
    assert [c.fmt for c in save_choices_for(declared)] == ["csv", "hdf5"]


@pytest.mark.parametrize("key", _ALL)
def test_every_entry_offered_for_a_kind_is_one_it_can_write(key, tmp_path):
    """The dialog never offers a format the result refuses: each entry of
    each built-in result type is saved through the path the dialog takes."""
    result = _factories(tmp_path)[key]()
    choices = save_choices_for(result)
    assert choices, f"{key} offers nothing to save as"
    supported = {normalize_format(fmt) for fmt in result.supported_formats}
    assert len({choice.name_filter for choice in choices}) == len(choices)
    for index, choice in enumerate(choices):
        assert choice.fmt in supported, f"{key} offers {choice.fmt!r} but refuses it"
        target, fmt = resolve_save_target(
            result, tmp_path / f"out{index}" / key, choice.name_filter
        )
        assert fmt == choice.fmt and target.name == key + choice.suffix
        receipt = result.save(target, fmt)
        assert receipt.primary.exists()


def _all_result_classes():
    # Importing the registries defines every built-in result class.
    import imswitch.improcess.processors  # noqa: F401
    import imswitch.improcess.reconstructors  # noqa: F401
    from imswitch.improcess.processors import _AVAILABLE_PROCESSOR_CLASSES
    from imswitch.improcess.reconstructors import _AVAILABLE_RECONSTRUCTOR_CLASSES

    for classes in (_AVAILABLE_PROCESSOR_CLASSES, _AVAILABLE_RECONSTRUCTOR_CLASSES):
        list(classes.values())                      # resolve lazy entries, if any
    seen, stack = [], [ProcessingResult]
    while stack:
        cls = stack.pop()
        for sub in cls.__subclasses__():
            if sub not in seen:
                seen.append(sub)
                stack.append(sub)
    return seen


def test_every_declared_format_of_every_result_class_has_a_dialog_entry():
    """A class that declares a format the dialog cannot label would fail when
    its result is saved from the menu, not here; so it fails here."""
    classes = _all_result_classes()
    assert LocalizationResult in classes
    for cls in classes:
        formats = cls.__dict__.get("supported_formats")
        if formats is None:
            continue
        choices = choices_for_formats(formats)
        assert [c.fmt for c in choices] == [normalize_format(f) for f in formats], cls
        assert all(FORMAT_CHOICES[c.fmt] is c for c in choices)


# -- the selected entry decides --------------------------------------------


@pytest.mark.parametrize("selected,fmt,name", [
    (PICASSO, "picasso", "table.hdf5"),
    (CSV, "csv", "table.csv"),
    (THUNDERSTORM, "thunderstorm", "table.csv"),
    (IMSWITCH_HDF5, "hdf5", "table.h5"),
])
def test_the_selected_entry_decides_the_format_and_adds_the_suffix(selected, fmt, name):
    target, resolved = resolve_save_target(_locs(), "/data/table", selected)
    assert resolved == fmt
    assert target == Path("/data") / name


def test_a_suffix_that_fits_the_entry_is_kept_and_another_is_not_replaced():
    locs = _locs()
    # .hdf5 is ambiguous on its own: the entry says which layout.
    assert resolve_save_target(locs, "/d/a.hdf5", IMSWITCH_HDF5) == (Path("/d/a.hdf5"), "hdf5")
    assert resolve_save_target(locs, "/d/a.hdf5", PICASSO) == (Path("/d/a.hdf5"), "picasso")
    # A dotted name loses nothing: the suffix is appended.
    assert resolve_save_target(locs, "/d/run.v1", CSV) == (Path("/d/run.v1.csv"), "csv")
    assert resolve_save_target(_image(), "/d/a.tif", "OME-TIFF (*.ome.tif)") == (
        Path("/d/a.tif"), "tiff",
    )
    assert resolve_save_target(_image(), "/d/a", "OME-Zarr (*.ome.zarr)") == (
        Path("/d/a.ome.zarr"), "zarr",
    )


def test_without_a_selected_entry_the_suffix_is_the_fallback():
    locs = _locs()
    assert resolve_save_target(locs, "/d/a.hdf5")[1] == "picasso"
    assert resolve_save_target(locs, "/d/a.h5")[1] == "hdf5"
    assert resolve_save_target(locs, "/d/a.csv")[1] == "csv"
    # No suffix that fits, or a filter this result does not offer: the default.
    assert resolve_save_target(locs, "/d/a") == (Path("/d/a.hdf5"), "picasso")
    assert resolve_save_target(locs, "/d/a", "OME-TIFF (*.ome.tif)") == (
        Path("/d/a.hdf5"), "picasso",
    )
    image = _image()
    assert resolve_save_target(image, "/d/a.ome.zarr")[1] == "zarr"
    assert resolve_save_target(image, "/d/a.h5")[1] == "hdf5"
    assert resolve_save_target(image, "/d/a") == (Path("/d/a.ome.tif"), "tiff")


# -- ThunderSTORM CSV -------------------------------------------------------


def _assert_same_table(written, read):
    for column in written.locs.dtype.names:
        np.testing.assert_array_equal(read.locs[column], written.locs[column], err_msg=column)


def test_thunderstorm_csv_has_thunderstorms_header_and_counts_frames_from_one(tmp_path):
    result = _locs()
    path = export_thunderstorm_csv(result, tmp_path / "ts.csv")
    header, first = path.read_text().splitlines()[:2]
    assert header == (
        '"id","frame","x [nm]","y [nm]","sigma [nm]","intensity [photon]","uncertainty [nm]"'
    )
    cells = first.split(",")
    assert cells[0] == "1" and cells[1] == str(int(result.locs.frame[0]) + 1)
    assert sniff_localization_format(path) == "thunderstorm-csv"


def test_thunderstorm_csv_round_trips_through_our_reader(tmp_path):
    result = _locs()
    receipt = result.save(tmp_path / "ts.csv", "thunderstorm")
    assert {p.name for p in receipt.files} == {"ts.csv", "ts.provenance.json"}

    back = read_localizations(tmp_path / "ts.csv", pixel_size_nm=100.0)

    assert back.dims == "2D" and back.count == result.count
    _assert_same_table(result, back)


def test_thunderstorm_csv_round_trips_a_3d_table_with_an_elliptical_psf(tmp_path):
    result = _locs(with_z=True, round_psf=False)
    path = export_thunderstorm_csv(result, tmp_path / "ts3d.csv")
    assert path.read_text().splitlines()[0] == (
        '"id","frame","x [nm]","y [nm]","z [nm]","sigma1 [nm]","sigma2 [nm]",'
        '"intensity [photon]","uncertainty_xy [nm]","uncertainty_z [nm]"'
    )

    back = read_localizations(path, pixel_size_nm=100.0)

    assert back.dims == "3D"
    _assert_same_table(result, back)


def test_thunderstorm_csv_writes_one_lateral_uncertainty_where_the_axes_differ(tmp_path):
    locs = localizations_from_columns({
        "frame": np.array([0]), "x_nm": np.array([10.0]), "y_nm": np.array([20.0]),
        "lp_x_nm": np.array([3.0]), "lp_y_nm": np.array([4.0]),
    })
    result = LocalizationResult("aniso", locs, pixel_size_nm=100.0)
    back = read_localizations(
        export_thunderstorm_csv(result, tmp_path / "a.csv"), pixel_size_nm=100.0
    )
    expected = np.float32(np.sqrt((3.0 ** 2 + 4.0 ** 2) / 2.0))
    assert back.locs.lp_x_nm[0] == back.locs.lp_y_nm[0] == expected


def test_thunderstorm_is_a_format_name_workflows_can_use():
    from imswitch.improcess.workflows.runner import _SUFFIX

    assert normalize_format("thunderstorm") == "thunderstorm"
    assert normalize_format("ThunderSTORM-CSV") == "thunderstorm"
    assert _SUFFIX["thunderstorm"] == ".csv"
    with pytest.raises(UnsupportedSaveFormat):
        _image().save("/nowhere/x.csv", "thunderstorm")


# -- the controller ---------------------------------------------------------


class _Signal:
    def __init__(self):
        self.emitted = []

    def emit(self, *args):
        self.emitted.append(args)


@pytest.fixture
def harness(monkeypatch):
    """A FileIOController with only what the save path touches.

    ``answer`` is what the file dialog returns, ``folder`` what the folder
    dialog returns; ``warnings`` collects the message boxes instead of
    showing them.
    """
    controller = FileIOController.__new__(FileIOController)
    state = SimpleNamespace(
        controller=controller, results=[], active=None, answer=None, folder=None,
        asked=[], warnings=[], errors=[],
        status=_Signal(), saved=_Signal(),
    )
    controller._widget = object()
    controller._saveFolder = controller._dataFolder = None
    controller._commChannel = SimpleNamespace(
        sigStatusMessage=state.status, sigResultSaved=state.saved,
    )
    controller._logger = SimpleNamespace(
        debug=lambda *a, **k: None, info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: state.errors.append(a[0] if a else ""),
    )
    controller._main = SimpleNamespace(reconstructionController=SimpleNamespace(
        getActiveResult=lambda: state.active,
        getAllResults=lambda: [(r.name, r) for r in state.results],
    ))
    controller._warnUser = lambda title, text: state.warnings.append((title, text))

    def ask_for_file(_widget, **kwargs):
        state.asked.append(kwargs)
        return state.answer

    monkeypatch.setattr(file_io_module.guitools, "askForFilePath", ask_for_file)
    monkeypatch.setattr(
        file_io_module.guitools, "askForFolderPath", lambda *_a, **_k: state.folder
    )
    return state


def _status(harness):
    return [args[0] for args in harness.status.emitted]


def test_the_dialog_lists_the_active_results_formats_with_the_default_selected(harness):
    harness.active = _locs()
    harness.answer = (None, None)                      # cancelled

    harness.controller.saveCurrent("reconstruction")

    asked = harness.asked[0]
    assert asked["nameFilter"].split(";;") == [PICASSO, CSV, THUNDERSTORM, IMSWITCH_HDF5]
    assert asked["initialFilter"] == PICASSO
    assert asked["isSaving"] and asked["returnSelectedFilter"]
    assert harness.saved.emitted == [] and harness.warnings == []


def test_saving_a_table_as_picasso_writes_the_pair_and_names_the_files(harness, tmp_path):
    harness.active = _locs("storm")
    harness.answer = (str(tmp_path / "table"), PICASSO)

    harness.controller.saveCurrent("reconstruction")

    assert sorted(p.name for p in tmp_path.iterdir()) == ["table.hdf5", "table.yaml"]
    with h5py.File(tmp_path / "table.hdf5", "r") as handle:
        assert "locs" in handle and "localizations" not in handle
    assert _status(harness) == [f"Saved storm: {tmp_path / 'table.hdf5'}, table.yaml"]
    assert harness.warnings == []
    result, receipt = harness.saved.emitted[0]
    assert result is harness.active and receipt.fmt == "picasso"


def test_the_same_hdf5_name_is_imswitchs_own_layout_when_that_entry_is_picked(
    harness, tmp_path,
):
    harness.active = _locs()
    harness.answer = (str(tmp_path / "table.hdf5"), IMSWITCH_HDF5)

    harness.controller.saveCurrent("reconstruction")

    assert [p.name for p in tmp_path.iterdir()] == ["table.hdf5"]
    with h5py.File(tmp_path / "table.hdf5", "r") as handle:
        assert "localizations" in handle and "locs" not in handle


def test_the_two_csv_entries_write_two_different_tables(harness, tmp_path):
    harness.active = _locs()
    harness.answer = (str(tmp_path / "plain"), CSV)
    harness.controller.saveCurrent("reconstruction")
    harness.answer = (str(tmp_path / "ts"), THUNDERSTORM)
    harness.controller.saveCurrent("reconstruction")

    assert (tmp_path / "plain.csv").read_text().startswith("frame,x_nm,y_nm")
    assert (tmp_path / "ts.csv").read_text().startswith('"id","frame","x [nm]"')
    assert harness.warnings == []


def test_a_dialog_that_reports_no_filter_falls_back_to_the_suffix(harness, tmp_path):
    """A stand-in (or a platform dialog) that answers with the path alone."""
    harness.active = _image()
    harness.answer = str(tmp_path / "stack.h5")

    harness.controller.saveCurrent("reconstruction")

    assert h5py.is_hdf5(tmp_path / "stack.h5")
    assert _status(harness) == [f"Saved img: {tmp_path / 'stack.h5'}"]


def test_a_named_result_is_saved_instead_of_the_active_one(harness, tmp_path):
    """The result list's own "Save result…" hands its entry over."""
    harness.active = _image()
    picked = _locs("picked")
    harness.answer = (str(tmp_path / "t"), CSV)

    harness.controller.saveCurrent("reconstruction", result=picked)

    assert harness.asked[0]["initialFilter"] == PICASSO
    assert (tmp_path / "t.csv").exists()
    assert harness.saved.emitted[0][0] is picked


def test_with_no_result_nothing_is_asked_and_the_status_says_so(harness):
    harness.controller.saveCurrent("reconstruction")

    assert harness.asked == []
    assert _status(harness) == ["Nothing to save: there is no active result."]


def test_a_save_that_fails_is_reported_with_its_reason(harness, tmp_path, monkeypatch):
    locs = _locs("storm")
    harness.active = locs

    def refuse(plan, document):
        raise OSError("No space left on device")

    monkeypatch.setattr(locs, "write_files", refuse)
    harness.answer = (str(tmp_path / "table"), PICASSO)

    harness.controller.saveCurrent("reconstruction")          # must not raise

    assert harness.warnings == [
        ("Save result", "Could not save storm.\n\nNo space left on device"),
    ]
    assert _status(harness) == ["Could not save storm: No space left on device"]
    assert harness.errors == ["Could not save storm: No space left on device"]
    assert harness.saved.emitted == []
    assert list(tmp_path.iterdir()) == [], "a failed save leaves nothing behind"


def test_save_all_writes_each_result_in_the_default_format_of_its_kind(harness, tmp_path):
    harness.results = [_image("cell"), _locs("storm")]
    harness.folder = str(tmp_path)

    harness.controller.saveAll("reconstruction")

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "cell.reconstruction.ome.tif",
        "storm.reconstruction.hdf5",
        "storm.reconstruction.yaml",
    ]
    assert sniff_localization_format(tmp_path / "storm.reconstruction.hdf5") == "picasso-hdf5"
    assert _status(harness) == [f"Saved 2 results to {tmp_path}"]
    assert harness.warnings == []


def test_save_all_numbers_a_name_that_is_taken_instead_of_overwriting(harness, tmp_path):
    harness.results = [_image("cell"), _locs("storm")]
    harness.folder = str(tmp_path)
    harness.controller.saveAll("reconstruction")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    # A companion alone is in the way of the next free name.
    (tmp_path / "storm.reconstruction_1.yaml").write_text("someone else's")

    harness.controller.saveAll("reconstruction")

    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == [
        "cell.reconstruction.ome.tif",
        "cell.reconstruction_1.ome.tif",
        "storm.reconstruction.hdf5",
        "storm.reconstruction.yaml",
        "storm.reconstruction_1.yaml",
        "storm.reconstruction_2.hdf5",
        "storm.reconstruction_2.yaml",
    ]
    assert all((tmp_path / name).read_bytes() == data for name, data in before.items())
    assert (tmp_path / "storm.reconstruction_1.yaml").read_text() == "someone else's"


def test_save_all_carries_on_past_a_result_that_fails_and_counts_both(
    harness, tmp_path, monkeypatch,
):
    broken = _image("broken")

    def refuse(plan, document):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(broken, "write_files", refuse)
    harness.results = [broken, _image("cell"), _locs("storm")]
    harness.folder = str(tmp_path)

    harness.controller.saveAll("reconstruction")              # must not raise

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "cell.reconstruction.ome.tif",
        "storm.reconstruction.hdf5",
        "storm.reconstruction.yaml",
    ]
    summary = f"Saved 2 of 3 results to {tmp_path}; 1 failed"
    assert _status(harness) == [f"{summary}: disk on fire"]
    assert harness.warnings == [("Save result", f"{summary}.\n\ndisk on fire")]
    assert harness.errors == ["Could not save broken: disk on fire"]


# -- the shared dialog helper ----------------------------------------------


def test_ask_for_file_path_returns_the_selected_filter_only_when_asked(monkeypatch):
    from qtpy import QtWidgets

    from imswitch.imcommon.view import guitools

    calls = []

    def get_save_file_name(self, parent, **kwargs):
        calls.append(kwargs)
        return "/d/table", CSV

    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", get_save_file_name)

    assert guitools.askForFilePath(None, nameFilter=CSV, isSaving=True) == "/d/table"
    assert "initialFilter" not in calls[0]
    assert guitools.askForFilePath(
        None, nameFilter=f"{PICASSO};;{CSV}", initialFilter=PICASSO, isSaving=True,
        returnSelectedFilter=True,
    ) == ("/d/table", CSV)
    assert calls[1]["initialFilter"] == PICASSO

    monkeypatch.setattr(
        QtWidgets.QFileDialog, "getSaveFileName", lambda self, parent, **kwargs: ("", "")
    )
    assert guitools.askForFilePath(None, isSaving=True) is None
    assert guitools.askForFilePath(None, isSaving=True, returnSelectedFilter=True) == (
        None, None,
    )


# -- the menu and the result list ------------------------------------------


def test_the_result_lists_context_menu_asks_to_save_that_entry(qtbot):
    from qtpy import QtWidgets

    from imswitch.improcess.view.ReconstructionView import ReconstructionView

    # Only the list and the two methods under test: the full view needs a
    # napari canvas, which a headless session cannot build.
    view = ReconstructionView.__new__(ReconstructionView)
    QtWidgets.QWidget.__init__(view)
    qtbot.addWidget(view)
    view.reconList = QtWidgets.QListWidget(view)
    result = _locs("storm")
    item = QtWidgets.QListWidgetItem("storm")
    item.setData(1, result)
    view.reconList.addItem(item)
    requested = []
    view.sigSaveResultRequested.connect(requested.append)

    assert view._reconListMenu(None) is None
    menu = view._reconListMenu(item)
    actions = menu.actions()
    assert [action.text() for action in actions] == ["Save result…"]
    actions[0].trigger()

    assert requested == [result]
