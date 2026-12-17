"""Hand a localization result to napari-storm's dock, as a dataset it lists.

napari-storm's dock keeps its own dataset list and never looks at the
viewer's layers, so a Points layer beside an open dock shows nothing in it.
What does load a dataset is the dock's own importer. Two routes, tried in
this order:

* **In memory**, when the installed napari-storm offers
  ``dock.add_localizations(...)`` (:data:`IN_MEMORY_METHOD`): the nanometre
  columns go straight in, no file is written.
* **A file**: the result is exported as a Picasso HDF5 + YAML pair
  (:mod:`~imswitch.improcess.analysis.smlm_export`) and the dock opens it
  with ``open_localization_data_file_and_get_dataset``. The YAML carries the
  pixel size, so napari-storm asks nothing.

The dock is called directly instead of through ``viewer.open(path,
plugin="napari-storm")`` for three reasons: its reader hook reports success
whatever happened; the hook looks the dock up by ``napari.current_viewer()``,
which misses a dock opened from the plugin menu and builds a second one; and
it always replaces what the dock holds, where ``merge=True`` adds beside it.

Only names napari-storm treats as public are used (the same ones its reader
hook and its scene code call), and every one is looked up at call time, so a
release that drops one fails with a sentence instead of an AttributeError.
Nothing here imports napari, Qt or napari-storm at module import.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

PLUGIN_NAME = "napari-storm"
#: The dock's display name in napari-storm's manifest.
WIDGET_NAME = "Napari STORM"
#: The exporter whose files napari-storm's Picasso importer understands.
EXPORT_FORMAT = "picasso-hdf5"
#: The method a napari-storm dock must have for the in-memory route. Called as
#: ``dock.add_localizations(name=..., x_nm=..., y_nm=..., z_nm=..., frame=...,
#: photons=..., lp_x_nm=..., lp_y_nm=..., lp_z_nm=..., pixelsize_nm=...,
#: merge=...)`` with keyword arguments only; it returns the dataset it added
#: (or a list of them), the object ``dock.unload_dataset`` accepts.
IN_MEMORY_METHOD = "add_localizations"


class StormHandoffError(RuntimeError):
    """napari-storm could not take the dataset; the message is for the user."""


class StormDimensionConflict(StormHandoffError):
    """The dock holds 2D data and was given 3D, or the other way round."""


def handles(endpoint) -> bool:
    """Whether ``endpoint`` is a file-based napari-storm endpoint in our viewer.

    Decided by what the endpoint *does*, not by its id, so a setup file that
    redefines the built-in (or a drop-in adapter with another id) gets the
    same working route.
    """
    return (
        getattr(endpoint, "lane", "") == "reader"
        and getattr(endpoint, "reader_plugin", None) == PLUGIN_NAME
        and getattr(endpoint, "export_format", None) == EXPORT_FORMAT
    )


def dock_class():
    """napari-storm's dock widget class, or ``None`` when it cannot be imported."""
    try:
        from napari_storm._dock_widget import napari_storm
    except Exception:  # noqa: BLE001 - optional dependency
        return None
    return napari_storm


def supports_in_memory(dock_or_class) -> bool:
    return callable(getattr(dock_or_class, IN_MEMORY_METHOD, None))


def ensure_dock(viewer, widget_name: str | None = WIDGET_NAME, cls=None):
    """The napari-storm dock of ``viewer``, opened if it is not there yet.

    ``cls`` is :func:`dock_class`'s answer when the caller has it; without
    it only the viewer is asked.

    A dock its reader hook made is registered under the viewer and found by
    ``get_instance``; one from the plugin menu may not be (napari can hand
    plugins a proxy of the viewer), but ``add_plugin_dock_widget`` returns
    the existing one instead of building another. It does not show a dock
    the user closed, so that is done here.
    """
    finder = getattr(cls, "get_instance", None)
    if callable(finder):
        try:
            dock = finder(viewer)
        except Exception:  # noqa: BLE001
            dock = None
        if dock is not None:
            _reveal(dock)
            return dock
    window = getattr(viewer, "window", None)
    add = getattr(window, "add_plugin_dock_widget", None)
    if not callable(add):
        raise StormHandoffError("this viewer cannot hold a napari plugin dock")
    try:
        wrapper, dock = add(PLUGIN_NAME, widget_name or WIDGET_NAME)
    except Exception as exc:  # noqa: BLE001 - an import error of the plugin lands here
        raise StormHandoffError(
            f"napari-storm's dock could not be opened ({exc}); reinstall it with "
            'pip install "imswitch2[storm]"'
        ) from exc
    if dock is None:
        raise StormHandoffError("napari-storm's dock could not be opened")
    _reveal(dock, wrapper)
    return dock


def _reveal(dock, wrapper=None) -> None:
    """Bring a dock that was closed or tabbed away back in front.

    ``wrapper`` is napari's dock around the plugin widget when the caller
    has it; otherwise the widget's ancestors are walked up to the first
    ``QDockWidget``.
    """
    try:
        chain = [dock]
        holder = wrapper
        if holder is None:
            holder = dock.parent()
            while holder is not None and not hasattr(holder, "toggleViewAction"):
                chain.append(holder)
                holder = holder.parent()
        for widget in chain:
            widget.show()
        if holder is not None:
            holder.show()
            holder.raise_()
    except Exception:  # noqa: BLE001 - cosmetic
        pass


def reveal(dock) -> None:
    _reveal(dock)


def loaded_datasets(dock) -> list:
    """What the dock lists now; empty when it is gone."""
    try:
        return list(getattr(dock, "localization_datasets", ()) or ())
    except Exception:  # noqa: BLE001 - a deleted Qt object raises RuntimeError
        return []


def still_loaded(dock, datasets) -> bool:
    """Whether at least one of ``datasets`` is still in the dock."""
    current = loaded_datasets(dock)
    return any(any(item is dataset for item in current) for dataset in datasets)


def _added_since(dock, before) -> list:
    return [d for d in loaded_datasets(dock) if not any(d is b for b in before)]


def _translate(exc: Exception) -> StormHandoffError:
    if type(exc).__name__ == "DimensionError":
        return StormDimensionConflict(
            "napari-storm cannot show 2D and 3D localizations together; unload "
            "what its dock holds first"
        )
    return StormHandoffError(str(exc) or type(exc).__name__)


def add_from_file(dock, path) -> list:
    """Load an exported Picasso file into ``dock``; returns the new datasets.

    Added beside whatever the dock already shows. The dataset is named after
    the file, which is named after the result.
    """
    opener = getattr(dock, "open_localization_data_file_and_get_dataset", None)
    if not callable(opener):
        raise StormHandoffError(
            "this napari-storm has no open_localization_data_file_and_get_dataset; "
            "update napari-storm"
        )
    before = loaded_datasets(dock)
    try:
        ok = opener(file_path=Path(path).as_posix(), merge=bool(before))
    except Exception as exc:  # noqa: BLE001 - reported to the user
        raise _translate(exc) from exc
    added = _added_since(dock, before)
    if not ok or not added:
        raise StormHandoffError(
            f"napari-storm did not load {Path(path).name} (its own message is in the log)"
        )
    return added


def _usable(values) -> bool:
    return bool(len(values)) and bool(np.any(np.asarray(values) > 0))


def in_memory_arguments(result) -> dict[str, Any]:
    """The keyword arguments :data:`IN_MEMORY_METHOD` is called with.

    Nanometres throughout, as the canonical table holds them. A column the
    result does not really have is left out instead of sent as zeros: z for
    2D data, a precision or photon column with nothing above zero in it.
    """
    locs = result.locs
    names = getattr(np.asarray(locs).dtype, "names", None) or ()
    arguments: dict[str, Any] = {
        "name": str(getattr(result, "name", "") or "localizations"),
        "x_nm": np.asarray(locs["x_nm"], dtype=np.float64),
        "y_nm": np.asarray(locs["y_nm"], dtype=np.float64),
        "frame": np.asarray(locs["frame"]),
        "pixelsize_nm": float(result.pixel_size_nm),
    }
    three_d = getattr(result, "dims", "2D") == "3D"
    if three_d:
        arguments["z_nm"] = np.asarray(locs["z_nm"], dtype=np.float64)
    optional = ["photons", "lp_x_nm", "lp_y_nm"] + (["lp_z_nm"] if three_d else [])
    for column in optional:
        if column in names and _usable(locs[column]):
            arguments[column] = np.asarray(locs[column], dtype=np.float64)
    return arguments


def add_from_result(dock, result) -> list:
    """Add ``result`` to ``dock`` without a file; returns the new datasets."""
    add = getattr(dock, IN_MEMORY_METHOD, None)
    if not callable(add):
        raise StormHandoffError(f"this napari-storm has no {IN_MEMORY_METHOD}")
    before = loaded_datasets(dock)
    try:
        returned = add(**in_memory_arguments(result), merge=bool(before))
    except Exception as exc:  # noqa: BLE001 - reported to the user
        raise _translate(exc) from exc
    if isinstance(returned, (list, tuple)):
        added = list(returned)
    elif returned is None or isinstance(returned, bool):
        added = _added_since(dock, before)
    else:
        added = [returned]
    if not added:
        raise StormHandoffError("napari-storm added no dataset")
    return added


def remove(dock, datasets) -> tuple[int, bool]:
    """Unload ``datasets`` from ``dock``.

    Returns ``(removed, supported)``; ``supported`` is False when this
    napari-storm has no ``unload_dataset``, and the datasets then stay.
    """
    unload = getattr(dock, "unload_dataset", None)
    if not callable(unload):
        return 0, False
    removed = 0
    for dataset in datasets:
        try:
            if any(item is dataset for item in loaded_datasets(dock)) and unload(dataset):
                removed += 1
        except Exception:  # noqa: BLE001 - the dock may be half closed
            continue
    return removed, True


def watch(dock, callback):
    """Call ``callback()`` whenever the dock's dataset list changes.

    Returns a token for :func:`unwatch`, or ``None`` when this napari-storm
    has no dataset store to subscribe to.
    """
    store = getattr(dock, "dataset_store", None)
    subscribe = getattr(store, "subscribe", None)
    if not callable(subscribe):
        return None

    def listener(_event=None):
        callback()

    try:
        subscribe(listener)
    except Exception:  # noqa: BLE001
        return None
    return listener


def unwatch(dock, token) -> None:
    if token is None:
        return
    try:
        unsubscribe = getattr(getattr(dock, "dataset_store", None), "unsubscribe", None)
        if callable(unsubscribe):
            unsubscribe(token)
    except Exception:  # noqa: BLE001
        pass


__all__ = [
    "EXPORT_FORMAT",
    "IN_MEMORY_METHOD",
    "PLUGIN_NAME",
    "StormDimensionConflict",
    "StormHandoffError",
    "WIDGET_NAME",
    "add_from_file",
    "add_from_result",
    "dock_class",
    "ensure_dock",
    "handles",
    "in_memory_arguments",
    "loaded_datasets",
    "remove",
    "reveal",
    "still_loaded",
    "supports_in_memory",
    "unwatch",
    "watch",
]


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
