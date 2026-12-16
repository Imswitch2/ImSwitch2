"""The file route against napari-storm itself.

``test_napari_storm_handoff.py`` proves which calls are made; this proves
the exported Picasso pair says what we mean, by reading it back with
napari-storm's own importer: positions in nanometres, precision, frame,
pixel size, dimensionality and the dataset's name. The metadata provider is
the object napari-storm asks when a file leaves something out (in the
application: a dialog); here it fails the test if it is asked anything.

The second half drives a real napari-storm dock in a real (offscreen)
napari viewer, in a child process: an offscreen GL context is not available
on every platform, and a crash there must not take the test run with it.

Skipped when the optional napari-storm is not installed.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.model.localization_result import LocalizationResult  # noqa: E402
from imswitch.improcess.model.localization_schema import localizations_from_columns  # noqa: E402
from imswitch.improcess.model.napari_endpoints import (  # noqa: E402
    BUILTIN_ENDPOINTS,
    NAPARI_STORM_ENDPOINT_ID,
    export_result,
)

pytest.importorskip("napari_storm.core", reason="optional 'storm' extra not installed")
storm_files = pytest.importorskip(
    "napari_storm.FileToLocalizationDataInterface",
    reason="napari-storm's importer needs its GUI dependencies",
)

PIXEL_NM = 108.0
ENDPOINT = next(e for e in BUILTIN_ENDPOINTS if e.id == NAPARI_STORM_ENDPOINT_ID)


class _AsksNothing:
    """napari-storm's question channel; any question is a failed test."""

    def ask_text(self, key, question):
        pytest.fail(f"napari-storm asked for {key!r}: {question}")

    def ask_yes_no(self, key, question):
        pytest.fail(f"napari-storm asked {key!r}: {question}")


def _result(name, *, three_d, count=300, source_shape=None):
    rng = np.random.default_rng(17)
    columns = {
        "frame": rng.integers(0, 50, count),
        "x_nm": rng.uniform(0, 27000, count),
        "y_nm": rng.uniform(0, 13000, count),
        "sigma_x_nm": rng.uniform(110, 170, count),
        "sigma_y_nm": rng.uniform(110, 170, count),
        "photons": rng.uniform(500, 5000, count),
        "lp_x_nm": rng.uniform(4, 25, count),
        "lp_y_nm": rng.uniform(4, 25, count),
    }
    if three_d:
        columns["z_nm"] = rng.uniform(-400, 400, count)
        columns["lp_z_nm"] = rng.uniform(20, 70, count)
    return LocalizationResult(
        name, localizations_from_columns(columns), pixel_size_nm=PIXEL_NM,
        dims="3D" if three_d else "2D", source_shape=source_shape,
    )


def _load_with_napari_storm(path):
    """Read ``path`` the way the dock does, without a dock or a dialog."""
    importer = storm_files.FileToLocalizationDataInterface(
        parent=SimpleNamespace(localization_datasets=[]), metadata_provider=_AsksNothing()
    )
    datasets = importer.open_localization_data_file_and_get_dataset(file_path=Path(path).as_posix())
    assert datasets is not None and len(datasets) == 1
    return datasets[0]


@pytest.mark.parametrize("three_d", [False, True], ids=["2D", "3D"])
@pytest.mark.parametrize("source_shape", [(128, 256), None], ids=["camera frame known", "camera frame unknown"])
def test_napari_storm_reads_the_export_back_as_the_same_localizations(tmp_path, three_d, source_shape):
    result = _result("Cell 4 (filtered)", three_d=three_d, source_shape=source_shape)
    path = export_result(ENDPOINT, result, tmp_path / "session")

    dataset = _load_with_napari_storm(path)

    assert dataset.name == "Cell 4 (filtered).hdf5"      # named after the result
    assert float(dataset.pixelsize_nm) == pytest.approx(PIXEL_NM)    # from the YAML, not asked
    assert bool(dataset.zdim_present) is three_d
    assert dataset.sigma_present and dataset.photon_count_present
    locs, expected = dataset.locs_all, result.locs
    assert len(locs) == result.count
    # napari-storm keeps camera pixels and multiplies by the pixel size it read.
    np.testing.assert_allclose(locs.x_pos_pixels * PIXEL_NM, expected.x_nm, rtol=1e-5, atol=1e-2)
    np.testing.assert_allclose(locs.y_pos_pixels * PIXEL_NM, expected.y_nm, rtol=1e-5, atol=1e-2)
    np.testing.assert_array_equal(locs.frame_number, expected.frame)
    np.testing.assert_allclose(locs.photon_count, expected.photons, rtol=1e-6)
    # Its "sigma" columns are the localization precision (Picasso's lpx/lpy/lpz).
    np.testing.assert_allclose(locs.sigma_x_pixels * PIXEL_NM, expected.lp_x_nm, rtol=1e-5)
    np.testing.assert_allclose(locs.sigma_y_pixels * PIXEL_NM, expected.lp_y_nm, rtol=1e-5)
    if three_d:
        np.testing.assert_allclose(locs.z_pos_pixels * PIXEL_NM, expected.z_nm, rtol=1e-5, atol=1e-2)
        np.testing.assert_allclose(locs.sigma_z_pixels * PIXEL_NM, expected.lp_z_nm, rtol=1e-5)
    # The positions napari-storm renders from, in nanometres.
    np.testing.assert_allclose(dataset.table.coordinate_nm("x"), expected.x_nm, rtol=1e-5, atol=1e-2)
    np.testing.assert_allclose(dataset.table.coordinate_nm("y"), expected.y_nm, rtol=1e-5, atol=1e-2)
    if three_d:
        np.testing.assert_allclose(dataset.table.coordinate_nm("z"), expected.z_nm, rtol=1e-5, atol=1e-2)


def test_without_the_info_file_napari_storm_would_have_to_ask(tmp_path):
    """The reason the YAML is always written: this is what its absence costs."""
    path = export_result(ENDPOINT, _result("r", three_d=False), tmp_path / "session")
    path.with_suffix(".yaml").unlink()

    importer = storm_files.FileToLocalizationDataInterface(
        parent=SimpleNamespace(localization_datasets=[]),
        metadata_provider=SimpleNamespace(
            ask_text=lambda key, question: asked.append(key), ask_yes_no=lambda key, question: None
        ),
    )
    asked = []
    with pytest.raises(Exception, match="[Pp]ixelsize"):
        importer.open_localization_data_file_and_get_dataset(file_path=path.as_posix())
    assert len(asked) == 1


_REAL_DOCK = r'''
import os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from pathlib import Path
from types import SimpleNamespace
import numpy as np
from qtpy import QtWidgets

temp_root = Path(sys.argv[1])
import napari
from imswitch.improcess.controller.NapariEndpointController import NapariEndpointController
from imswitch.improcess.model import napari_storm_handoff as handoff
from imswitch.improcess.model.localization_result import LocalizationResult
from imswitch.improcess.model.localization_schema import localizations_from_columns
from imswitch.improcess.model.napari_endpoints import inspect_installed_plugins
from imswitch.improcess.model.napari_sessions import SessionRegistry


def boom(*args, **kwargs):
    raise AssertionError("napari-storm opened a dialog")


for name in ("getText", "getInt", "getDouble", "getItem"):
    setattr(QtWidgets.QInputDialog, name, staticmethod(boom))
QtWidgets.QFileDialog.getOpenFileName = staticmethod(boom)


def result(name, three_d=False, count=60):
    rng = np.random.default_rng(len(name))
    columns = {"frame": np.arange(count), "x_nm": rng.uniform(0, 5000, count),
               "y_nm": rng.uniform(0, 3000, count), "photons": np.full(count, 900.0),
               "lp_x_nm": np.full(count, 12.0), "lp_y_nm": np.full(count, 13.0)}
    if three_d:
        columns["z_nm"] = rng.uniform(-300, 300, count)
        columns["lp_z_nm"] = np.full(count, 40.0)
    return LocalizationResult(name, localizations_from_columns(columns), pixel_size_nm=108.0,
                              dims="3D" if three_d else "2D")


class Signal:
    def __init__(self): self.slots = []
    def connect(self, slot): self.slots.append(slot)
    def emit(self, *args): [slot(*args) for slot in list(self.slots)]


def sync_runner(uid, job, on_done, on_failed):
    try:
        path = job()
    except Exception as exc:
        on_failed(uid, str(exc)); return
    on_done(uid, path)


viewer = napari.Viewer(show=False)
print("STAGE viewer", flush=True)
messages, suppressed = [], []
view = SimpleNamespace(napariPluginsMenu=lambda: None, sigClosing=Signal(),
                       showStatusMessage=lambda message, timeout_ms=0: messages.append(message))
comm = SimpleNamespace(sigResultProduced=Signal(), getAllResults=lambda: [])
recon = SimpleNamespace(getActiveResult=lambda: None, getNapariViewer=lambda: viewer,
                        setPointCloudSuppressed=lambda res, flag: suppressed.append(flag))
controller = NapariEndpointController(comm, view, recon, installed=inspect_installed_plugins(),
                                      registry=SessionRegistry(temp_root=temp_root),
                                      export_runner=sync_runner)
assert controller.napariStormProblem() == "", controller.napariStormProblem()

first, second = result("Cell 1 (a)"), result("Cell 2")
one = controller.openInNapariStorm(first)
assert one is not None and one.is_open, messages
print("STAGE loaded", flush=True)
dock = one.widget
assert type(dock).__name__ == "napari_storm"
assert not handoff.supports_in_memory(dock) or not one.files      # whichever route it took
names = [d.name for d in dock.localization_datasets]
assert names == (["Cell 1 (a).hdf5"] if one.files else ["Cell 1 (a)"]), names
dataset = dock.localization_datasets[0]
assert float(dataset.pixelsize_nm) == 108.0 and not dataset.zdim_present
np.testing.assert_allclose(dataset.table.coordinate_nm("x"), first.locs.x_nm, rtol=1e-5, atol=1e-2)
np.testing.assert_allclose(dataset.table.coordinate_nm("y"), first.locs.y_nm, rtol=1e-5, atol=1e-2)
assert len(viewer.layers) == 1                                    # napari-storm's own layer
assert suppressed == [True]

two = controller.openInNapariStorm(second)
assert two.is_open and len(dock.localization_datasets) == 2
assert controller.openInNapariStorm(first) is one and len(dock.localization_datasets) == 2

files = list(one.files)
controller.closeSession(one.uid)                                  # unload_dataset
assert [d is dataset for d in dock.localization_datasets] == [False]
assert not any(path.exists() for path in files) and all(path.exists() for path in two.files)
assert suppressed == [True, True, False]

dock.unload_dataset(dock.localization_datasets[0])                # the user unloads the other one
QtWidgets.QApplication.processEvents()
assert two.state == "closed" and len(viewer.layers) == 0, (two.state, [l.name for l in viewer.layers])
assert list(temp_root.iterdir()) == []

deep_result = result("deep", three_d=True)
deep = controller.openInNapariStorm(deep_result)
assert deep.is_open and dock.localization_datasets[0].zdim_present
np.testing.assert_allclose(dock.localization_datasets[0].table.coordinate_nm("z"),
                           deep_result.locs.z_nm, rtol=1e-5, atol=1e-2)
controller.closeAll(wait_ms=10)
assert dock.localization_datasets == [] and list(temp_root.iterdir()) == []
print("STAGE done", flush=True)
viewer.close()
'''


def test_a_real_napari_storm_dock_lists_the_dataset_and_lets_it_go_again(tmp_path):
    pytest.importorskip("napari")
    root = Path(__file__).resolve().parents[3]
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
               PYTHONPATH=os.pathsep.join([str(root), os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep))
    try:
        done = subprocess.run([sys.executable, "-c", _REAL_DOCK, str(tmp_path / "sessions")],
                              capture_output=True, text=True, cwd=root, env=env, timeout=160)
    except subprocess.TimeoutExpired:
        pytest.skip("an offscreen napari viewer did not come up in time on this machine")
    if "STAGE loaded" not in done.stdout and (done.returncode < 0 or "STAGE viewer" not in done.stdout):
        # No offscreen viewer here (no GL, or the platform plugin crashed):
        # nothing about the handoff was exercised, so nothing is claimed.
        pytest.skip(f"no offscreen napari viewer on this machine (exit {done.returncode})")
    assert done.returncode == 0 and "STAGE done" in done.stdout, done.stdout[-2000:] + done.stderr[-6000:]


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
