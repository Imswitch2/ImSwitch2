"""A result made of graphs, a table and named arrays rather than of pixels.

Most analyses answer with numbers: a resolution and the curve it was read
from, a table of regions, a set of fitted profiles. Each analysis has a
result type that knows how to compute and draw its own, but what they *hold*
is the same three things, and that is what this type is: the graphs
(:class:`~.plotting.PlotPayload`), one table, and any arrays worth keeping
beside them.

It has two uses. It is what a saved analysis reopens as -- the curves and
rows of an FRC or a colocalization run, without the analysis object that
made them -- and it is what a Python step or a script returns when its
answer is "these curves and these numbers":

    MeasurementResult("decay", plots=[PlotPayload("Decay", "t (s)", "counts",
                      [PlotSeries("raw", y, x)])], records=[{"tau_s": 1.2}])

It saves as HDF5 or Zarr with one layout (``plots``, ``table``, ``arrays``;
see :mod:`~.container_io`), and as CSV, which holds the table when there is
one and otherwise the curves side by side.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import numpy as np

from imswitch.improcess.model.plotting import PlotPayload
from imswitch.improcess.model.result import ProcessingResult, ViewMode

#: Layout id in the result marker of a file holding ``plots`` / ``table`` / ``arrays``.
MEASUREMENT_LAYOUT = "measurement"


class MeasurementResult(ProcessingResult):
    """Graphs, a table and named arrays, in any combination."""

    publishes_table_rows = True
    supported_formats = ("hdf5", "zarr", "csv")

    def __init__(
        self,
        name: str,
        *,
        plots: list[PlotPayload] | None = None,
        columns: list[str] | None = None,
        records: list[dict[str, Any]] | None = None,
        arrays: dict[str, Any] | None = None,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        self._plots = list(plots or [])
        self._records = [dict(record) for record in (records or [])]
        if columns is None:
            seen: dict[str, None] = {}
            for record in self._records:
                seen.update(dict.fromkeys(str(key) for key in record))
            columns = list(seen)
        self._columns = [str(column) for column in columns]
        self.arrays: dict[str, np.ndarray] = {
            str(key): np.asarray(value) for key, value in (arrays or {}).items()
        }
        for key in self.arrays:
            if not key or "/" in key:
                raise ValueError(f"{key!r} cannot name an array")
        # A graph is the natural face of a result that has one; without one
        # it is the table.
        self.kind = str(kind or ("curve" if self._plots else "table"))
        super().__init__(
            name=name,
            data=self._numeric_face(),
            axis_labels=["Row", "Column"],
            view_modes=[ViewMode("Table", (0, 1))],
            display_levels=None,
        )
        self.metadata = dict(metadata or {})

    def _numeric_face(self) -> np.ndarray:
        """The numeric columns of the table as ``(rows, columns)``: what
        ``data`` is for a result that is not an array."""
        numeric = []
        for column in self._columns:
            values = [record.get(column) for record in self._records]
            if values and all(
                isinstance(value, (int, float, np.integer, np.floating))
                and not isinstance(value, bool) for value in values
            ):
                numeric.append(np.asarray(values, dtype=np.float64))
        if not numeric:
            return np.zeros((len(self._records), 0), dtype=np.float64)
        return np.column_stack(numeric)

    def plot_payloads(self) -> list[PlotPayload]:
        return list(self._plots)

    def title_untitled_plots(self) -> None:
        """Give every graph without a title this result's name."""
        from dataclasses import replace

        self._plots = [
            plot if plot.title else replace(plot, title=str(self.name)) for plot in self._plots
        ]

    def table_columns(self) -> list[str]:
        return list(self._columns)

    def table_records(self) -> list[dict[str, Any]]:
        return [dict(record) for record in self._records]

    def list_summary(self) -> str | None:
        parts = []
        if self._plots:
            parts.append(f"{len(self._plots)} graph" + ("s" if len(self._plots) != 1 else ""))
        if self._records:
            parts.append(f"{len(self._records)} row" + ("s" if len(self._records) != 1 else ""))
        if self.arrays:
            parts.append(f"{len(self.arrays)} array" + ("s" if len(self.arrays) != 1 else ""))
        return ", ".join(parts) or None

    # -- saving ------------------------------------------------------------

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
            write_measurement_csv(plan.primary, self)
            write_companion_json(plan.primary, document)
        elif plan.fmt in ("hdf5", "zarr"):
            with open_container(plan.primary, plan.fmt, "w") as container:
                write_measurement(container, self, arrays=self.arrays)
                embed_document(container, document)
        else:
            raise ValueError(f"{type(self).__name__} saves as CSV, HDF5 or Zarr, got {plan.fmt!r}")

    @classmethod
    def read_container(cls, container, *, name: str = "") -> "MeasurementResult":
        """What :func:`write_measurement` wrote, whichever result type wrote it."""
        from imswitch.improcess.model.container_io import (
            read_marker, read_plots, read_table,
        )

        marker = read_marker(container) or {}
        columns, records = read_table(container["table"]) if "table" in container else ([], [])
        arrays = {}
        if "arrays" in container:
            group = container["arrays"]
            arrays = {key: group.read(key) for key in group.array_names()}
        return cls(
            name or str(marker.get("name") or "") or "measurement",
            plots=read_plots(container["plots"]) if "plots" in container else [],
            columns=columns,
            records=records,
            arrays=arrays,
            kind=str(marker.get("kind") or "") or None,
            metadata=container.json_attr("metadata", {}) or {},
        )


def write_measurement(container, result, *, arrays: dict[str, Any] | None = None) -> None:
    """The graphs and the table of ``result`` in an open container.

    For any result type: it writes what ``plot_payloads()`` and
    ``table_records()`` return, under ``plots`` and ``table``, plus the
    marker that lets the file reopen as a :class:`MeasurementResult`. A
    result type with a layout of its own to keep calls this as well, so
    every such file can be read the same way.
    """
    from imswitch.improcess.model.container_io import (
        write_marker, write_plots, write_table,
    )
    from imswitch.improcess.model.points_table_result import _plain_metadata

    write_marker(container, result, MEASUREMENT_LAYOUT)
    if "metadata" not in container.attr_names():
        metadata = getattr(result, "metadata", None)
        if isinstance(metadata, dict):
            container.set_attr(
                "metadata", json.dumps(_plain_metadata(metadata), ensure_ascii=False)
            )
    payloads = list(result.plot_payloads())
    if payloads:
        write_plots(container.group("plots"), payloads)
    columns = list(result.table_columns())
    records = list(result.table_records())
    if columns or records:
        if not columns:
            seen: dict[str, None] = {}
            for record in records:
                seen.update(dict.fromkeys(str(key) for key in record))
            columns = list(seen)
        write_table(container.group("table"), columns, records)
    if arrays:
        group = container.group("arrays")
        for key, value in arrays.items():
            group.write(str(key), np.asarray(value))


def write_measurement_csv(path: Path, result) -> None:
    """The table as CSV; with no table, the curves side by side.

    Curves of different lengths share the file by leaving their short
    columns empty, so each pair of columns is one series exactly as drawn.
    """
    columns = list(result.table_columns())
    records = list(result.table_records())
    with open(path, "w", newline="", encoding="utf-8") as handle:
        if columns or records:
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            for record in records:
                writer.writerow({key: _csv_cell(value) for key, value in record.items()})
            return
        writer = csv.writer(handle)
        header, series_columns = [], []
        for payload in result.plot_payloads():
            for series in payload.series:
                if series.kind == "image":
                    continue
                y = np.asarray(series.y).ravel()
                x = (np.asarray(series.x).ravel() if series.x is not None
                     else np.arange(y.size, dtype=np.float64))
                header += [f"{series.name} x [{payload.x_label}]" if payload.x_label
                           else f"{series.name} x", str(series.name)]
                series_columns += [x, y]
        writer.writerow(header)
        for row in range(max((len(column) for column in series_columns), default=0)):
            writer.writerow([
                _csv_cell(column[row]) if row < len(column) else "" for column in series_columns
            ])


def _csv_cell(value: Any) -> Any:
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value)
    if hasattr(value, "item"):
        return value.item()
    return value


__all__ = [
    "MEASUREMENT_LAYOUT",
    "MeasurementResult",
    "write_measurement",
    "write_measurement_csv",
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
