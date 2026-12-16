"""A table of points with per-point properties.

A Points layer taken back from a napari plugin is a set of coordinates and
whatever columns the plugin attached. It is **not** a localization result:
nothing says the points are emitters, that there is a frame column, photon
counts, or a fit uncertainty, and a ``LocalizationResult`` that lacked them
would still be offered every SMLM processor. So the points land as a plain
table -- ``kind = "table"`` -- and become localizations only through an
explicit conversion that asks for the column mapping.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from imswitch.improcess.model.result import ProcessingResult, ViewMode


class PointsTableResult(ProcessingResult):
    """``(N, D)`` coordinates plus named property columns, one row per point."""

    kind = "table"

    def __init__(
        self,
        name: str,
        coordinates: np.ndarray | Any,
        *,
        axis_names: list[str] | None = None,
        properties: dict[str, Any] | None = None,
        coordinate_scale: list[float] | None = None,
        scale_unit: str = "px",
        metadata: dict[str, Any] | None = None,
    ):
        coords = np.asarray(coordinates, dtype=np.float64)
        if coords.ndim != 2:
            raise ValueError(f"coordinates must be (N, D), got shape {coords.shape}")
        count, ndim = coords.shape
        self.axis_names = list(axis_names or _default_axis_names(ndim))
        if len(self.axis_names) != ndim:
            raise ValueError("axis_names must name every coordinate column")
        self.properties: dict[str, np.ndarray] = {}
        for key, values in (properties or {}).items():
            column = np.asarray(values)
            if column.ndim != 1 or len(column) != count:
                raise ValueError(f"property {key!r} must have one value per point")
            self.properties[str(key)] = column
        self.coordinate_scale = list(coordinate_scale or [1.0] * ndim)
        numeric = [
            np.asarray(column, dtype=np.float64)
            for column in self.properties.values()
            if np.asarray(column).dtype.kind in "biuf"
        ]
        data = np.column_stack([coords, *numeric]) if numeric else coords
        super().__init__(
            name=name,
            data=data,
            axis_labels=["Point", "Column"],
            view_modes=[ViewMode("Table", (0, 1))],
            display_levels=None,
            scale_unit=scale_unit,
        )
        self.metadata = dict(metadata or {})

    @property
    def count(self) -> int:
        return int(np.asarray(self.data).shape[0])

    @property
    def coordinates(self) -> np.ndarray:
        return np.asarray(self.data)[:, : len(self.axis_names)]

    def table_columns(self) -> list[str]:
        return [*self.axis_names, *self.properties.keys()]

    def table_records(self) -> list[dict[str, Any]]:
        coords = self.coordinates
        records = []
        for index in range(self.count):
            row = {name: float(coords[index, axis]) for axis, name in enumerate(self.axis_names)}
            for key, column in self.properties.items():
                value = column[index]
                row[key] = value.item() if hasattr(value, "item") else value
            records.append(row)
        return records


    supported_formats = ("hdf5", "zarr", "csv")

    def plan_save(self, path: Path, fmt: str):
        from imswitch.improcess.model.save_protocol import SavePlan, companion_json_path

        path = Path(path)
        if fmt == "csv":
            return SavePlan(path, fmt, (companion_json_path(path),))
        return SavePlan(path, fmt)

    def write_files(self, plan, document) -> None:
        from imswitch.improcess.model.container_io import embed_document, open_container
        from imswitch.improcess.model.save_protocol import write_companion_json

        if plan.fmt == "csv":
            self._save_csv(plan.primary)
            write_companion_json(plan.primary, document)
        elif plan.fmt in ("hdf5", "zarr"):
            with open_container(plan.primary, plan.fmt, "w") as container:
                self.write_container(container)
                embed_document(container, document)
        else:
            raise ValueError(f"points table supports CSV, HDF5 or Zarr, got {plan.fmt!r}")

    def _save_csv(self, path: Path) -> None:
        import csv

        columns = self.table_columns()
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            for record in self.table_records():
                writer.writerow(record)

    def write_container(self, container) -> None:
        """The table in an open HDF5 file or Zarr store, the same in both:
        ``coordinates`` as ``(N, D)``, one array per property under
        ``properties``, and the axis names, scale, unit and metadata as
        attributes. Any graphs the result draws go under ``plots``."""
        from imswitch.improcess.model.container_io import (
            array_names_for, write_marker, write_plots,
        )

        write_marker(container, self, POINTS_TABLE_LAYOUT)
        container.write("coordinates", self.coordinates)
        group = container.group("properties")
        keys = list(self.properties)
        names = array_names_for(keys)
        group.set_attr("columns", keys)
        group.set_attr("arrays", names)
        for key, name in zip(keys, names):
            group.write(name, np.asarray(self.properties[key]))
        container.set_attrs({
            # JSON text, as this file has always held them.
            "axis_names": json.dumps(list(self.axis_names)),
            "coordinate_scale": json.dumps([float(value) for value in self.coordinate_scale]),
            "scale_unit": str(self.scale_unit),
            "metadata": json.dumps(_plain_metadata(self.metadata), ensure_ascii=False),
        })
        payloads = self.plot_payloads()
        if payloads:
            write_plots(container.group("plots"), payloads)

    @classmethod
    def read_container(cls, container, *, name: str = "") -> "PointsTableResult":
        """The table :meth:`write_container` wrote. A subclass's file reopens
        as the plain table (or as points in their frame): its coordinates,
        properties and metadata, not the analysis object that produced them."""
        from imswitch.improcess.model.container_io import read_marker

        marker = read_marker(container) or {}
        coordinates = container.read("coordinates")
        properties = {}
        if "properties" in container:
            group = container["properties"]
            names = group.array_names()
            keys = [str(key) for key in group.json_attr("columns", names)]
            arrays = [str(key) for key in group.json_attr("arrays", keys)]
            properties = {key: group.read(array) for key, array in zip(keys, arrays)}
        metadata = container.json_attr("metadata", {}) or {}
        arguments = dict(
            axis_names=container.json_attr("axis_names"),
            properties=properties,
            coordinate_scale=container.json_attr("coordinate_scale"),
            scale_unit=str(container.attr("scale_unit", "px") or "px"),
        )
        label = name or str(marker.get("name") or "") or "points"
        if marker.get("kind") == "points" or (not marker and "frame" in metadata):
            from imswitch.improcess.model.points_result import PointsResult

            frame_index = metadata.pop("frame_index", None)
            return PointsResult(
                label, coordinates, frame=str(metadata.pop("frame", "") or "unknown"),
                frame_index=frame_index, metadata=metadata, **arguments,
            )
        return PointsTableResult(label, coordinates, metadata=metadata, **arguments)


#: Layout id in the result marker of a file :meth:`PointsTableResult.write_container` wrote.
POINTS_TABLE_LAYOUT = "points-table"


def _plain_metadata(metadata: dict) -> dict:
    """Metadata as JSON, without the graph that has its own place in the file."""
    from imswitch.improcess.model.container_io import jsonable
    from imswitch.improcess.model.footprint import HISTORY_KEY
    from imswitch.improcess.model.provenance import PROVENANCE_KEY

    return jsonable({
        key: value for key, value in (metadata or {}).items()
        if key not in (HISTORY_KEY, PROVENANCE_KEY)
    })


def _default_axis_names(ndim: int) -> list[str]:
    names = ["z", "y", "x"]
    return names[-ndim:] if ndim <= 3 else [f"d{i}" for i in range(ndim)]


__all__ = ["POINTS_TABLE_LAYOUT", "PointsTableResult"]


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
