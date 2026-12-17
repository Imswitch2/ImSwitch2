"""*Open in napari-storm*: the result becomes a dataset in napari-storm's dock.

Stub docks stand in for napari-storm, shaped like the two kinds a user can
have installed: one that only opens files (napari-storm 3.1 to 3.3) and one
that also takes arrays (the ``add_localizations`` it does not have yet). The
controller is the real one, driven the way the menu and the render panel
drive it, so what is checked is which route is taken, what napari-storm is
handed, and what is cleaned up afterwards. Nothing here imports napari-storm;
``test_napari_storm_file_route.py`` reads the exported file with the real
package.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy import QtWidgets  # noqa: E402

from imswitch.improcess.controller.NapariEndpointController import (  # noqa: E402
    NapariEndpointController,
)
from imswitch.improcess.model import napari_storm_handoff as handoff  # noqa: E402
from imswitch.improcess.model.localization_result import LocalizationResult  # noqa: E402
from imswitch.improcess.model.localization_schema import localizations_from_columns  # noqa: E402
from imswitch.improcess.model.napari_endpoints import (  # noqa: E402
    BUILTIN_ENDPOINTS,
    NAPARI_STORM_ENDPOINT_ID,
    InstalledPlugins,
    InstalledWidget,
    NapariEndpoint,
)
from imswitch.improcess.model.napari_sessions import SessionRegistry  # noqa: E402

PIXEL_NM = 108.0


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


# -- stand-ins for napari-storm ---------------------------------------------------

class DimensionError(Exception):
    """Named like napari-storm's own, which is how the handoff recognises it."""


class _Store:
    def __init__(self):
        self.listeners = []

    def subscribe(self, listener):
        self.listeners.append(listener)
        return listener

    def unsubscribe(self, listener):
        self.listeners.remove(listener)

    def emit(self):
        for listener in list(self.listeners):
            listener(object())


class _DockBase:
    """What every napari-storm dock has: a dataset list, a store, a file importer."""

    def __init__(self):
        self.localization_datasets = []
        self.dataset_store = _Store()
        self.file_calls = []
        self.zdim = None

    def _add(self, dataset, merge):
        if merge and self.zdim is not None and self.zdim != dataset.zdim_present:
            raise DimensionError("Merging 2D and 3D localization datasets is not supported")
        if not merge:
            self.localization_datasets.clear()
        self.zdim = dataset.zdim_present
        self.localization_datasets.append(dataset)
        self.dataset_store.emit()
        return dataset

    def open_localization_data_file_and_get_dataset(self, merge=False, file_path=None):
        import h5py

        self.file_calls.append({"file_path": file_path, "merge": merge})
        if not Path(file_path).exists() or not Path(file_path).with_suffix(".yaml").exists():
            return False
        with h5py.File(file_path, "r") as handle:
            names = handle["locs"].dtype.names
        self._add(SimpleNamespace(name=file_path.split("/")[-1], file_path=file_path,
                                  zdim_present="z" in names), merge)
        return True


class _Unloading:
    def unload_dataset(self, dataset):
        if not any(item is dataset for item in self.localization_datasets):
            return False
        self.localization_datasets[:] = [d for d in self.localization_datasets if d is not dataset]
        if not self.localization_datasets:
            self.zdim = None
        self.dataset_store.emit()
        return True


class FileOnlyDock(_Unloading, _DockBase):
    """napari-storm as released: files in, ``unload_dataset`` out."""


class InMemoryDock(_Unloading, _DockBase):
    """A napari-storm with the in-memory import the handoff feature-detects."""

    def __init__(self):
        super().__init__()
        self.memory_calls = []

    def add_localizations(self, *, name, x_nm, y_nm, frame, pixelsize_nm, merge=False, z_nm=None,
                          photons=None, lp_x_nm=None, lp_y_nm=None, lp_z_nm=None):
        self.memory_calls.append(dict(
            name=name, x_nm=x_nm, y_nm=y_nm, frame=frame, pixelsize_nm=pixelsize_nm, merge=merge,
            z_nm=z_nm, photons=photons, lp_x_nm=lp_x_nm, lp_y_nm=lp_y_nm, lp_z_nm=lp_z_nm,
        ))
        return self._add(SimpleNamespace(name=name, zdim_present=z_nm is not None), merge)


class BrokenInMemoryDock(InMemoryDock):
    def add_localizations(self, **kwargs):
        raise TypeError("add_localizations() got an unexpected keyword argument 'x_nm'")


class NoUnloadDock(_DockBase):
    """A napari-storm too old to unload one dataset."""


# -- the application around the controller ------------------------------------------

class _Viewer:
    def __init__(self, dock_class):
        self.layers = []
        self.dock_class = dock_class
        self.dock = None
        self.dock_requests = []
        self.opened = []
        self.window = SimpleNamespace(add_plugin_dock_widget=self._add_dock)

    def _add_dock(self, plugin_name, widget_name):
        self.dock_requests.append((plugin_name, widget_name))
        if self.dock is None:
            self.dock = self.dock_class()
        return SimpleNamespace(show=lambda: None, raise_=lambda: None), self.dock

    def open(self, path, plugin=None):          # the reader hook: must not be used
        self.opened.append((path, plugin))
        return []


class _View(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.menu = QtWidgets.QMenu(self)
        self.messages = []
        self.sigClosing = SimpleNamespace(connect=lambda slot: None)

    def napariPluginsMenu(self):
        return self.menu

    def showStatusMessage(self, message, timeout_ms=6000):
        self.messages.append(message)


class _Signal:
    def __init__(self):
        self.slots = []
        self.emitted = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        self.emitted.append(args)
        for slot in list(self.slots):
            slot(*args)


_INSTALLED = InstalledPlugins(
    plugin_names=frozenset({"napari-storm"}),
    widgets=(InstalledWidget("napari-storm", "Napari STORM"),),
    reader_plugins=frozenset({"napari-storm"}),
)


def _sync_runner(session_uid, job, on_done, on_failed):
    try:
        path = job()
    except Exception as exc:  # noqa: BLE001
        on_failed(session_uid, str(exc))
        return
    on_done(session_uid, path)


def _result(name="Cell 1", *, three_d=False, precision=True, count=40, seed=5):
    rng = np.random.default_rng(seed)
    columns = {
        "frame": np.arange(count),
        "x_nm": rng.uniform(0, 5000, count),
        "y_nm": rng.uniform(0, 3000, count),
        "photons": rng.uniform(500, 5000, count),
    }
    if precision:
        columns["lp_x_nm"] = rng.uniform(5, 20, count)
        columns["lp_y_nm"] = rng.uniform(5, 20, count)
    if three_d:
        columns["z_nm"] = rng.uniform(-300, 300, count)
        if precision:
            columns["lp_z_nm"] = rng.uniform(20, 60, count)
    return LocalizationResult(name, localizations_from_columns(columns), pixel_size_nm=PIXEL_NM,
                              dims="3D" if three_d else "2D")


def _app(tmp_path, dock_class, *, result=None, config=None, installed=_INSTALLED):
    """The controller with a stub viewer whose napari-storm dock is ``dock_class``."""
    viewer = _Viewer(dock_class)
    view = _View()
    current = {"result": result}
    suppressed = []
    comm = SimpleNamespace(
        sigResultProduced=_Signal(),
        sigOpenInNapariStormRequested=_Signal(),
        sigNapariStormAvailabilityChanged=_Signal(),
        getAllResults=lambda: [],
        opener=None,
    )
    comm.setNapariStormOpener = lambda opener: setattr(comm, "opener", opener)
    recon = SimpleNamespace(
        getActiveResult=lambda: current["result"],
        getNapariViewer=lambda: viewer,
        setPointCloudSuppressed=lambda res, flag: suppressed.append((res, flag)),
    )
    storm = SimpleNamespace(**{name: getattr(handoff, name) for name in handoff.__all__})
    storm.dock_class = lambda: dock_class
    controller = NapariEndpointController(
        comm, view, recon,
        processing_config=config,
        installed=installed,
        registry=SessionRegistry(temp_root=tmp_path),
        export_runner=_sync_runner,
        storm_handoff=storm,
    )
    return SimpleNamespace(controller=controller, viewer=viewer, view=view, comm=comm,
                           suppressed=suppressed, current=current)


# -- feature detection ------------------------------------------------------------------

def test_the_in_memory_route_is_detected_by_the_method_and_nothing_else():
    assert handoff.supports_in_memory(InMemoryDock) and handoff.supports_in_memory(InMemoryDock())
    assert not handoff.supports_in_memory(FileOnlyDock) and not handoff.supports_in_memory(None)
    assert handoff.IN_MEMORY_METHOD == "add_localizations"


def test_only_file_based_napari_storm_endpoints_are_handled():
    builtin = next(e for e in BUILTIN_ENDPOINTS if e.id == NAPARI_STORM_ENDPOINT_ID)
    assert handoff.handles(builtin)
    detached = NapariEndpoint(id="x", label="x", lane="detached", plugin_name="napari-storm",
                              reader_plugin="napari-storm", export_format="picasso-hdf5",
                              kinds=("localization",), verified=True)
    other = NapariEndpoint(id="y", label="y", lane="reader", plugin_name="other", reader_plugin="other",
                           export_format="picasso-hdf5", kinds=("localization",), verified=True)
    assert not handoff.handles(detached) and not handoff.handles(other)
    assert [e.id for e in BUILTIN_ENDPOINTS if handoff.handles(e)] == [NAPARI_STORM_ENDPOINT_ID]


def test_the_handoff_module_imports_neither_napari_nor_napari_storm():
    import subprocess
    import sys

    code = (
        "import sys\n"
        "import imswitch.improcess.model.napari_storm_handoff\n"
        "bad = [m for m in ('napari', 'napari_storm', 'smlm_view3d') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          cwd=Path(__file__).resolve().parents[3])
    assert done.returncode == 0, done.stderr


# -- the file route (napari-storm as released) ----------------------------------------------

def test_without_an_in_memory_import_the_result_is_loaded_from_an_exported_file(qapp, tmp_path):
    result = _result("Cell 1 (drift corrected)")
    app = _app(tmp_path, FileOnlyDock, result=result)

    session = app.controller.openInNapariStorm(result)

    assert session.is_open and session.endpoint.id == NAPARI_STORM_ENDPOINT_ID
    dock = app.viewer.dock
    assert app.viewer.dock_requests == [("napari-storm", "Napari STORM")]
    assert app.viewer.opened == []                       # not through the reader hook
    assert app.viewer.layers == []                       # and no Points layer of ours
    # One dataset, named after the result, read from a file with its YAML beside it.
    assert [d.name for d in dock.localization_datasets] == ["Cell 1 (drift corrected).hdf5"]
    call = dock.file_calls[0]
    assert call["merge"] is False and "\\" not in call["file_path"]
    exported = Path(call["file_path"])
    assert exported.exists() and exported.with_suffix(".yaml").exists()
    assert set(session.files) == {exported, exported.with_suffix(".yaml")}
    assert session.plugin_objects == dock.localization_datasets
    assert session.dock is None                          # the dock is napari-storm's, not the session's
    assert "Opened Cell 1 (drift corrected) in napari-storm" in app.view.messages[-1]
    assert "temporary Picasso file" in app.view.messages[-1]


def test_the_exported_files_live_as_long_as_the_session_and_go_with_it(qapp, tmp_path):
    result = _result()
    app = _app(tmp_path, FileOnlyDock, result=result)
    session = app.controller.openInNapariStorm(result)
    files, temp_dir, dock = list(session.files), session.temp_dir, app.viewer.dock
    assert all(path.exists() for path in files)

    app.controller.closeSession(session.uid)

    assert session.state == "closed"
    assert dock.localization_datasets == []              # unloaded through unload_dataset
    assert not temp_dir.exists() and not any(path.exists() for path in files)
    assert dock.dataset_store.listeners == []            # and no listener left behind


def test_a_second_result_is_added_beside_the_first_and_each_session_owns_its_own(qapp, tmp_path):
    first, second = _result("A", seed=1), _result("B", seed=2)
    app = _app(tmp_path, FileOnlyDock, result=first)
    one = app.controller.openInNapariStorm(first)
    two = app.controller.openInNapariStorm(second)
    dock = app.viewer.dock

    assert [call["merge"] for call in dock.file_calls] == [False, True]
    assert [d.name for d in dock.localization_datasets] == ["A.hdf5", "B.hdf5"]

    app.controller.closeSession(one.uid)

    assert [d.name for d in dock.localization_datasets] == ["B.hdf5"]
    assert two.is_open and all(path.exists() for path in two.files)


def test_opening_the_same_result_twice_does_not_load_it_twice(qapp, tmp_path):
    result = _result()
    app = _app(tmp_path, FileOnlyDock, result=result)
    first = app.controller.openInNapariStorm(result)
    again = app.controller.openInNapariStorm(result)

    assert again is first
    assert len(app.viewer.dock.localization_datasets) == 1 and len(app.viewer.dock.file_calls) == 1
    assert "already open in napari-storm" in app.view.messages[-1]


def test_unloading_the_dataset_inside_napari_storm_closes_the_session(qapp, tmp_path):
    result = _result()
    app = _app(tmp_path, FileOnlyDock, result=result)
    session = app.controller.openInNapariStorm(result)
    temp_dir = session.temp_dir

    app.viewer.dock.unload_dataset(app.viewer.dock.localization_datasets[0])   # the user does it
    QtWidgets.QApplication.processEvents()               # the prune is queued behind the store's event

    assert session.state == "closed" and not temp_dir.exists()
    # ... and the result can be opened again afterwards.
    assert app.controller.openInNapariStorm(result).is_open


def test_a_napari_storm_without_unload_keeps_the_dataset_and_says_so(qapp, tmp_path):
    result = _result("Cell 9")
    app = _app(tmp_path, NoUnloadDock, result=result)
    session = app.controller.openInNapariStorm(result)

    app.controller.closeSession(session.uid)

    assert session.state == "closed"
    assert len(app.viewer.dock.localization_datasets) == 1
    assert "cannot unload a dataset" in app.view.messages[-1] and "Cell 9" in app.view.messages[-1]


def test_a_file_napari_storm_refuses_fails_the_session_and_removes_the_export(qapp, tmp_path):
    class Refusing(FileOnlyDock):
        def open_localization_data_file_and_get_dataset(self, merge=False, file_path=None):
            return False

    result = _result()
    app = _app(tmp_path, Refusing, result=result)

    session = app.controller.openInNapariStorm(result)

    failed = [s for s in app.controller.registry.all_sessions() if s.state == "failed"]
    assert session is not None and failed == [session]
    assert "did not load" in session.error and "failed" in app.view.messages[-1]
    assert list(tmp_path.iterdir()) == []               # the export went with the failure
    assert app.suppressed == []


def test_two_and_three_dimensional_results_swap_when_the_dock_holds_only_ours(qapp, tmp_path):
    flat, deep = _result("flat"), _result("deep", three_d=True)
    app = _app(tmp_path, FileOnlyDock, result=flat)
    first = app.controller.openInNapariStorm(flat)

    second = app.controller.openInNapariStorm(deep)

    # napari-storm cannot show both; the dock held nothing but our dataset,
    # so that session was closed to make room.
    assert first.state == "closed" and second.is_open
    assert [d.name for d in app.viewer.dock.localization_datasets] == ["deep.hdf5"]


def test_a_dimension_clash_with_data_the_user_loaded_is_refused_not_resolved(qapp, tmp_path):
    deep = _result("deep", three_d=True)
    app = _app(tmp_path, FileOnlyDock, result=deep)
    dock = handoff.ensure_dock(app.viewer, cls=FileOnlyDock)
    theirs = SimpleNamespace(name="their 2D data", zdim_present=False)
    dock._add(theirs, merge=False)                       # loaded in napari-storm by hand

    app.controller.openInNapariStorm(deep)

    assert dock.localization_datasets == [theirs]
    assert "2D and 3D" in app.view.messages[-1]
    assert app.controller.registry.sessions() == []


# -- the in-memory route (a napari-storm that offers one) ----------------------------------------

def test_with_an_in_memory_import_no_file_is_written(qapp, tmp_path):
    result = _result("Cell 2", three_d=True)
    app = _app(tmp_path, InMemoryDock, result=result)

    session = app.controller.openInNapariStorm(result)

    dock = app.viewer.dock
    assert session.is_open and session.files == [] and session.temp_dir is None
    assert dock.file_calls == [] and list(tmp_path.iterdir()) == []
    call = dock.memory_calls[0]
    assert call["name"] == "Cell 2" and call["merge"] is False and call["pixelsize_nm"] == PIXEL_NM
    # Nanometres, as the canonical table holds them; no pixel round trip.
    np.testing.assert_array_equal(call["x_nm"], result.locs.x_nm)
    np.testing.assert_array_equal(call["y_nm"], result.locs.y_nm)
    np.testing.assert_array_equal(call["z_nm"], result.locs.z_nm)
    np.testing.assert_array_equal(call["frame"], result.locs.frame)
    np.testing.assert_array_equal(call["lp_x_nm"], result.locs.lp_x_nm)
    np.testing.assert_array_equal(call["lp_z_nm"], result.locs.lp_z_nm)
    np.testing.assert_array_equal(call["photons"], result.locs.photons)
    assert session.plugin_objects == dock.localization_datasets
    assert "in memory" in app.view.messages[-1]

    app.controller.closeSession(session.uid)
    assert dock.localization_datasets == []


def test_columns_the_result_does_not_have_are_left_out_instead_of_sent_as_zeros():
    flat = _result(precision=False)
    arguments = handoff.in_memory_arguments(flat)

    assert set(arguments) == {"name", "x_nm", "y_nm", "frame", "pixelsize_nm", "photons"}
    deep = handoff.in_memory_arguments(_result(three_d=True))
    assert {"z_nm", "lp_x_nm", "lp_y_nm", "lp_z_nm"} <= set(deep)


def test_a_failing_in_memory_import_falls_back_to_the_file_route(qapp, tmp_path, caplog):
    result = _result()
    app = _app(tmp_path, BrokenInMemoryDock, result=result)

    with caplog.at_level(logging.WARNING):
        session = app.controller.openInNapariStorm(result)

    dock = app.viewer.dock
    assert session.is_open and len(dock.file_calls) == 1 and len(session.files) == 2
    assert [d.name for d in dock.localization_datasets] == ["Cell 1.hdf5"]
    assert "temporary Picasso file" in app.view.messages[-1]
    assert any("in-memory import failed" in record.getMessage() for record in caplog.records)


# -- one path for the menu, the button and old setup files --------------------------------------------

def test_the_menu_offers_one_napari_storm_entry_and_it_takes_the_same_route(qapp, tmp_path):
    result = _result()
    app = _app(tmp_path, FileOnlyDock, result=result)
    app.controller.rebuildMenu()
    send = next(a.menu() for a in app.view.menu.actions() if a.text() == "Send current result to")
    storm_actions = [a for a in send.actions() if "storm" in a.text().lower()]
    assert [a.text() for a in storm_actions] == ["Open in napari-storm"]

    storm_actions[0].trigger()

    assert len(app.viewer.dock.localization_datasets) == 1 and app.viewer.layers == []


def test_the_render_panel_request_reaches_the_same_controller_path(qapp, tmp_path):
    result = _result()
    app = _app(tmp_path, FileOnlyDock)                  # nothing "current": the request names the result

    assert app.comm.opener is app.controller
    assert app.comm.sigNapariStormAvailabilityChanged.emitted
    app.comm.sigOpenInNapariStormRequested.emit(result)

    assert [d.name for d in app.viewer.dock.localization_datasets] == ["Cell 1.hdf5"]


@pytest.mark.parametrize("entry", [
    {"id": "napari-storm:dock", "label": "napari-storm", "lane": "dock", "plugin": "napari-storm",
     "widget": "Napari STORM", "kinds": ["localization"]},
    {"id": "napari-storm:reader", "label": "napari-storm (open exported Picasso file)", "lane": "reader",
     "plugin": "napari-storm", "reader": "napari-storm", "export": "picasso-hdf5", "kinds": ["localization"]},
], ids=["napari-storm:dock", "napari-storm:reader"])
def test_a_setup_file_with_an_old_napari_storm_id_gets_the_working_entry_and_a_log_line(
        qapp, tmp_path, entry, caplog):
    result = _result()
    with caplog.at_level(logging.INFO):
        app = _app(tmp_path, FileOnlyDock, result=result, config={"napariEndpoints": [entry]})

    notes = [r.getMessage() for r in caplog.records if "napari endpoints:" in r.getMessage()]
    assert len(notes) == 1 and entry["id"] in notes[0]
    offered = [e for e, _ok, _why in app.controller.offeredEndpoints(result)]
    assert [e.id for e in offered] == [NAPARI_STORM_ENDPOINT_ID]
    assert handoff.handles(offered[0])
    assert app.controller.napariStormEndpoint() is offered[0]
    app.controller.sendTo(offered[0], result)
    assert len(app.viewer.dock.localization_datasets) == 1 and app.viewer.layers == []


def test_the_problem_names_the_install_line_when_napari_storm_is_missing(qapp, tmp_path):
    result = _result()
    app = _app(tmp_path, FileOnlyDock, result=result, installed=InstalledPlugins())

    problem = app.controller.napariStormProblem()

    assert 'pip install "imswitch2[storm]"' in problem and "Rescan" in problem
    assert app.controller.openInNapariStorm(result) is None
    assert app.viewer.dock is None
    assert _app(tmp_path, FileOnlyDock, result=result).controller.napariStormProblem() == ""


# -- the embedded point cloud -------------------------------------------------------------------------

def test_the_embedded_point_cloud_is_hidden_while_the_dock_shows_the_result_and_given_back(qapp, tmp_path):
    result = _result()
    app = _app(tmp_path, FileOnlyDock, result=result)

    session = app.controller.openInNapariStorm(result)
    assert app.suppressed == [(result, True)]

    app.controller.closeSession(session.uid)
    assert app.suppressed == [(result, True), (result, False)]


def test_closing_the_window_gives_every_point_cloud_back(qapp, tmp_path):
    first, second = _result("A", seed=1), _result("B", seed=2)
    app = _app(tmp_path, FileOnlyDock, result=first)
    app.controller.openInNapariStorm(first)
    app.controller.openInNapariStorm(second)

    app.controller.closeAll(wait_ms=10)

    assert sorted(flag for _res, flag in app.suppressed) == [False, False, True, True]
    assert app.viewer.dock.localization_datasets == [] and list(tmp_path.iterdir()) == []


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
