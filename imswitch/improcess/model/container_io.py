"""One way to write things that are not images into HDF5 and Zarr.

An image has a writer of its own (:mod:`~.result_io`). Everything else a
result can hold -- a table of measurements, the points of a detection, the
curves of a plot -- used to be written by each result type directly against
``h5py``, which is why those results had an HDF5 file and no Zarr store: the
layout existed only as calls into one library.

:class:`Container` is the small part of the two libraries that such a writer
needs, spelled once: named arrays, nested groups and attributes. A result
describes its layout against it and gets the same tree in both formats, so
"what is in the file" is one answer whichever container was asked for.

Three layouts are shared, because several result types hold the same things:

- a **table** (:func:`write_table`): one array per column, the column order
  in the ``columns`` attribute. Columnar rather than a compound dataset so
  that a column can be read on its own and so Zarr, which has no compound
  type every reader understands, holds the same thing as HDF5;
- **plots** (:func:`write_plots`): one group per graph, one group per series
  with its ``x`` and ``y``;
- the **result marker** (:func:`write_marker`): which result type wrote the
  file, so it can be reopened as that type and not as an anonymous array.

Text is UTF-8 in both: variable-length strings in HDF5, fixed-width unicode
in Zarr (the one string type zarr 2 and 3 both read). JSON has no NaN, so a
non-finite attribute is written to Zarr as the text ``"NaN"`` / ``"Infinity"``
/ ``"-Infinity"`` (Zarr's own convention for fill values) and read back as
the number.
"""

from __future__ import annotations

import json
import math
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from imswitch.imcommon.model.plotting import PlotPayload, PlotSeries

#: Root attribute naming the result type that wrote a file (JSON text).
MARKER_KEY = "imswitch_result"
MARKER_SCHEMA = "imswitch-result/1"

#: Layout names, written as the ``layout`` attribute of the group they describe.
TABLE_LAYOUT = "imswitch-table/1"
PLOTS_LAYOUT = "imswitch-plots/1"

_NON_FINITE = {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf}


class Container:
    """A group in an open HDF5 file or Zarr store, with one interface."""

    def __init__(self, node: Any, fmt: str):
        self.node = node
        self.fmt = fmt

    # -- structure --------------------------------------------------------

    def group(self, name: str) -> "Container":
        """The child group ``name``, created when it does not exist."""
        name = _node_name(name)
        if name in self:
            return Container(self.node[name], self.fmt)
        return Container(self.node.create_group(name), self.fmt)

    def __contains__(self, name: str) -> bool:
        try:
            return _node_name(name) in self.node
        except (TypeError, ValueError):
            return False

    def __getitem__(self, name: str) -> "Container":
        return Container(self.node[_node_name(name)], self.fmt)

    def group_names(self) -> list[str]:
        return sorted(name for name in self.node.keys() if not _is_array(self.node[name]))

    def array_names(self) -> list[str]:
        return sorted(name for name in self.node.keys() if _is_array(self.node[name]))

    # -- arrays -----------------------------------------------------------

    def write(self, name: str, values: Any, *, compress: bool = False) -> "Container":
        """Store ``values`` as the array ``name``; text becomes UTF-8.

        Returns the array as a :class:`Container`, for its attributes."""
        name = _node_name(name)
        array = np.asarray(values)
        if array.dtype.kind in "OUS":
            array = _as_text(array)
        if self.fmt == "hdf5":
            if array.dtype.kind == "U":
                import h5py

                return Container(self.node.create_dataset(
                    name, data=array.astype(object), dtype=h5py.string_dtype(encoding="utf-8")
                ), self.fmt)
            options = {"compression": "gzip"} if compress and array.size else {}
            return Container(self.node.create_dataset(name, data=array, **options), self.fmt)
        if array.dtype.kind == "U" and array.dtype.itemsize == 0:
            array = array.astype("<U1")          # zarr refuses a zero-width string
        if hasattr(self.node, "create_array"):
            target = self.node.create_array(name, shape=array.shape, dtype=array.dtype)
        else:  # zarr 2
            target = self.node.create_dataset(name, shape=array.shape, dtype=array.dtype)
        if array.size:
            target[...] = array
        return Container(target, self.fmt)

    def read(self, name: str) -> np.ndarray:
        """The array ``name``, with text as ``str`` whichever way it was stored."""
        node = self.node[_node_name(name)]
        array = np.asarray(node[...])
        if array.dtype.kind in "OS":
            return _as_text(array)
        return array

    # -- attributes -------------------------------------------------------

    def set_attr(self, key: str, value: Any) -> None:
        """One attribute. Scalars stay scalars, a flat list of numbers or of
        text stays a list, ``None`` is not written, and anything else is JSON
        text (as the image writer does). :meth:`json_attr` reads all three."""
        if value is None:
            return
        if isinstance(value, (np.bool_, np.integer, np.floating)):
            value = value.item()
        plain = _plain_list(value)
        if plain is not None:
            if self.fmt == "hdf5" and plain and isinstance(plain[0], str):
                import h5py

                self.node.attrs.create(
                    str(key), plain, dtype=h5py.string_dtype(encoding="utf-8")
                )
            else:
                self.node.attrs[str(key)] = plain
            return
        if isinstance(value, float) and not math.isfinite(value) and self.fmt != "hdf5":
            value = "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
        if not isinstance(value, (bool, int, float, str)):
            value = json.dumps(jsonable(value), ensure_ascii=False)
        self.node.attrs[str(key)] = value

    def set_attrs(self, attrs: dict[str, Any]) -> None:
        for key, value in attrs.items():
            self.set_attr(key, value)

    def attr(self, key: str, default: Any = None) -> Any:
        """The attribute ``key``: bytes decoded, numpy scalars unwrapped, a
        non-finite number restored. JSON text is returned as text; use
        :meth:`json_attr` for what :meth:`set_attr` serialised."""
        try:
            if key not in self.node.attrs:
                return default
            value = self.node.attrs[key]
        except Exception:
            return default
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        if isinstance(value, np.generic):
            value = value.item()
        if isinstance(value, str) and value in _NON_FINITE and self.fmt != "hdf5":
            return _NON_FINITE[value]
        return value

    def json_attr(self, key: str, default: Any = None) -> Any:
        value = self.attr(key)
        if value is None:
            return default
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                return default
        if isinstance(value, np.ndarray):
            return [
                item.decode("utf-8", errors="replace") if isinstance(item, bytes) else item
                for item in value.tolist()
            ]
        return value

    def attr_names(self) -> list[str]:
        return [str(key) for key in self.node.attrs.keys()]


@contextmanager
def open_container(path, fmt: str, mode: str = "r") -> Iterator[Container]:
    """Open ``path`` as an HDF5 file or a Zarr store; ``mode`` is ``r``, ``w`` or ``a``."""
    path = Path(path)
    if fmt == "hdf5":
        import h5py

        with h5py.File(str(path), mode) as handle:
            yield Container(handle, "hdf5")
    elif fmt == "zarr":
        import zarr

        yield Container(zarr.open_group(str(path), mode=mode), "zarr")
    else:
        raise ValueError(f"{fmt!r} is not a container format; expected 'hdf5' or 'zarr'")


def embed_document(container: Container, document) -> None:
    """The provenance document on the root of an open container."""
    from imswitch.improcess.model.save_protocol import embed_hdf5, embed_zarr

    if document is None:
        return
    if container.fmt == "hdf5":
        embed_hdf5(container.node, document)
    else:
        embed_zarr(container.node, document)


# --------------------------------------------------------------------------
# the result marker
# --------------------------------------------------------------------------

def write_marker(container: Container, result, layout: str) -> None:
    """Say which result type this is, and what every result carries.

    ``layout`` names how the file is laid out (``"points-table"``, ``"row"``,
    ...) and is what a reader dispatches on: a subclass of a result type
    writes its parent's layout and reopens as the parent at least.

    The identity attributes are the ones the image writer puts beside an
    image, under the same names, so one reader restores both.
    """
    container.set_attr(MARKER_KEY, {
        "schema": MARKER_SCHEMA,
        "layout": str(layout),
        "type": type(result).__name__,
        "kind": str(getattr(result, "kind", "") or ""),
        "name": str(getattr(result, "name", "") or ""),
    })
    for attribute in ("result_uid", "dataset_uid", "coordinate_space_uid", "kind"):
        value = getattr(result, attribute, None)
        if value:
            container.set_attr(attribute, str(value))
    lineage = getattr(result, "lineage", ()) or ()
    if lineage:
        container.set_attr("lineage", [str(item) for item in lineage])


def read_marker(container: Container) -> dict | None:
    marker = container.json_attr(MARKER_KEY)
    return marker if isinstance(marker, dict) else None


# --------------------------------------------------------------------------
# tables
# --------------------------------------------------------------------------

def write_table(container: Container, columns: list[str], records: list[dict],
                *, compress: bool = False) -> None:
    """``records`` as one array per column of ``container``.

    A column of numbers is float64 with ``None`` as NaN, unless every value
    is an integer (int64) or a boolean (bool); anything else is text, with a
    list or dict as JSON. The arrays are named after their columns where the
    name can be a node name; ``columns`` and ``arrays`` give both, in order.
    """
    columns = [str(column) for column in columns]
    names = array_names_for(columns)
    container.set_attr("layout", TABLE_LAYOUT)
    container.set_attr("row_count", len(records))
    container.set_attr("columns", columns)
    container.set_attr("arrays", names)
    for column, name in zip(columns, names):
        container.write(name, _column_array([row.get(column) for row in records]),
                        compress=compress)


def read_table(container: Container) -> tuple[list[str], list[dict]]:
    """``(columns, records)`` from a group :func:`write_table` wrote."""
    columns = [str(column) for column in container.json_attr("columns", [])]
    names = [str(name) for name in container.json_attr("arrays", columns)]
    arrays = [container.read(name) for name in names]
    count = min((len(array) for array in arrays), default=0)
    records = [
        {column: _cell(array[index]) for column, array in zip(columns, arrays)}
        for index in range(count)
    ]
    return columns, records


def read_table_columns(container: Container) -> dict[str, np.ndarray]:
    """The table as ``{column: array}``, for a reader that wants the columns."""
    columns = [str(column) for column in container.json_attr("columns", [])]
    names = [str(name) for name in container.json_attr("arrays", columns)]
    return {column: container.read(name) for column, name in zip(columns, names)}


def _column_array(values: list) -> np.ndarray:
    present = [value for value in values if value is not None]
    if present and all(isinstance(value, (bool, np.bool_)) for value in present) \
            and len(present) == len(values):
        return np.asarray(values, dtype=bool)
    numeric = all(
        isinstance(value, (int, float, np.integer, np.floating))
        and not isinstance(value, (bool, np.bool_))
        for value in present
    )
    if numeric and present:
        if len(present) == len(values) and all(
            isinstance(value, (int, np.integer)) for value in present
        ):
            try:
                return np.asarray(values, dtype=np.int64)
            except OverflowError:
                pass
        return np.asarray(
            [math.nan if value is None else float(value) for value in values], dtype=np.float64
        )
    if not values:
        return np.zeros(0, dtype=np.float64)
    return np.asarray([_text_cell(value) for value in values], dtype=str)


def _text_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(jsonable(value), ensure_ascii=False)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _cell(value: Any) -> Any:
    return value.item() if isinstance(value, np.generic) else value


def array_names_for(columns: list[str]) -> list[str]:
    """A node name per column: the column itself where that is one."""
    names: list[str] = []
    for index, column in enumerate(columns):
        name = column.replace("/", "_").strip() or f"column_{index}"
        if name in (".", "..") or name in names:
            name = f"column_{index}"
        names.append(name)
    return names


# --------------------------------------------------------------------------
# plots
# --------------------------------------------------------------------------

def write_plots(container: Container, payloads: list[PlotPayload]) -> None:
    """Every graph of a result: ``<i>/series/<j>/{x,y}`` plus labels.

    A series without ``x`` was drawn against the sample index and is written
    that way (no ``x`` array), so reading it back draws the same thing.
    """
    container.set_attr("layout", PLOTS_LAYOUT)
    container.set_attr("count", len(payloads))
    for index, payload in enumerate(payloads):
        plot = container.group(str(index))
        plot.set_attrs({
            "title": str(payload.title),
            "x_label": str(payload.x_label or ""),
            "y_label": str(payload.y_label or ""),
            "metadata": dict(payload.metadata or {}),
            "series_count": len(payload.series),
        })
        all_series = plot.group("series")
        for number, series in enumerate(payload.series):
            node = all_series.group(str(number))
            node.set_attrs({
                "name": str(series.name),
                "kind": str(series.kind),
                "style": dict(series.style or {}),
            })
            node.write("y", np.asarray(series.y))
            if series.x is not None:
                node.write("x", np.asarray(series.x))


def read_plots(container: Container) -> list[PlotPayload]:
    """The graphs :func:`write_plots` wrote, in order."""
    payloads = []
    for index in sorted((name for name in container.group_names() if name.isdigit()), key=int):
        plot = container[index]
        series = []
        if "series" in plot:
            all_series = plot["series"]
            for number in sorted(
                (name for name in all_series.group_names() if name.isdigit()), key=int
            ):
                node = all_series[number]
                series.append(PlotSeries(
                    name=str(node.attr("name", "")),
                    y=node.read("y"),
                    x=node.read("x") if "x" in node else None,
                    kind=str(node.attr("kind", "line")),
                    style=dict(node.json_attr("style", {}) or {}),
                ))
        payloads.append(PlotPayload(
            title=str(plot.attr("title", "")),
            x_label=str(plot.attr("x_label", "")),
            y_label=str(plot.attr("y_label", "")),
            series=series,
            metadata=dict(plot.json_attr("metadata", {}) or {}),
        ))
    return payloads


# --------------------------------------------------------------------------
# internals
# --------------------------------------------------------------------------

def _plain_list(value: Any) -> list | None:
    """``value`` as a flat list of finite numbers or of text, or ``None``."""
    if isinstance(value, np.ndarray):
        if value.ndim != 1:
            return None
        value = value.tolist()
    if not isinstance(value, (list, tuple)) or not value:
        return None
    if all(isinstance(item, str) for item in value):
        return list(value)
    if all(
        isinstance(item, (int, float)) and not isinstance(item, bool)
        and math.isfinite(item) for item in value
    ):
        return list(value)
    return None


def _node_name(name: Any) -> str:
    text = str(name)
    if not text or "/" in text or text in (".", ".."):
        raise ValueError(f"{text!r} cannot name an array or group")
    return text


def _is_array(node: Any) -> bool:
    return hasattr(node, "shape") and hasattr(node, "dtype")


def _as_text(array: np.ndarray) -> np.ndarray:
    if array.dtype.kind == "U":
        return array
    flat = [
        item.decode("utf-8", errors="replace") if isinstance(item, bytes) else
        ("" if item is None else str(item))
        for item in array.ravel().tolist()
    ]
    return np.asarray(flat, dtype=str).reshape(array.shape)


def jsonable(value: Any, _depth: int = 0) -> Any:
    """``value`` as JSON, whole: a table cell or a plot's metadata is data,
    and must not be shortened the way a provenance summary may be."""
    if isinstance(value, (np.bool_, np.integer, np.floating)):
        value = value.item()
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, np.ndarray):
        return jsonable(value.tolist(), _depth)
    if _depth >= 12:
        return str(value)
    if isinstance(value, dict):
        return {str(key): jsonable(item, _depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(item, _depth + 1) for item in value]
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


__all__ = [
    "MARKER_KEY",
    "MARKER_SCHEMA",
    "PLOTS_LAYOUT",
    "TABLE_LAYOUT",
    "Container",
    "array_names_for",
    "embed_document",
    "jsonable",
    "open_container",
    "read_marker",
    "read_plots",
    "read_table",
    "read_table_columns",
    "write_marker",
    "write_plots",
    "write_table",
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
