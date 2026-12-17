"""Objects followed through time: cell or particle tracks.

A tracker (the napari plugin ultrack, TrackMate through Fiji, a script)
hands back rows of ``[track_id, t, (z), y, x]`` and, when cells divide or
merge, a graph saying which track came from which. That is neither a table of
points (the rows are linked through time) nor a set of emitters, so it is a
result of its own, ``kind = "tracks"``.

The layout is napari's: a ``Tracks`` layer takes exactly this array, the graph
``{track_id: [parent_track_id, ...]}`` and per-row ``properties``, so a result
becomes a layer and a layer becomes a result without a conversion table.
Coordinates are in **index units**; ``coordinate_scale`` (one value per spatial
axis, in ``scale_unit``) and ``time_step`` (per frame, in ``time_unit``) turn
them into physical ones, the same way a ``PointsTableResult`` keeps its scale.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from imswitch.improcess.model.result import ProcessingResult, ViewMode

#: Name of the sidecar that carries what a CSV has no column for.
CSV_SIDECAR_SUFFIX = ".tracks.json"

#: Layout name in the result marker of an HDF5 file or Zarr store.
TRACKS_LAYOUT = "tracks"


class TracksResult(ProcessingResult):
    """``(N, 2 + D)`` rows ``[track_id, t, (z), y, x]``, a graph and per-row properties."""

    kind = "tracks"
    supported_formats = ("csv", "hdf5", "zarr")

    def __init__(
        self,
        name: str,
        tracks: np.ndarray | Any,
        *,
        graph: dict | None = None,
        properties: dict[str, Any] | None = None,
        axis_names: list[str] | None = None,
        coordinate_scale: list[float] | None = None,
        scale_unit: str = "px",
        time_step: float | None = None,
        time_unit: str = "frame",
        metadata: dict[str, Any] | None = None,
        **kwargs,
    ):
        array = np.asarray(tracks, dtype=np.float64)
        if array.ndim != 2:
            raise ValueError(f"tracks must be (N, 2 + D), got shape {array.shape}")
        count, width = array.shape
        spatial = width - 2
        if spatial not in (2, 3):
            raise ValueError(
                f"tracks are [track_id, t, (z), y, x]: 4 or 5 columns, got {width}"
            )
        if not np.all(np.isfinite(array)):
            raise ValueError("tracks hold a NaN or infinite value; every t and coordinate must be finite")
        for column, label in ((0, "track_id"), (1, "t")):
            if not np.all(array[:, column] == np.round(array[:, column])):
                raise ValueError(f"{label} must be integer-valued")
        self.tracks = array
        self.axis_names = list(axis_names or _default_axis_names(spatial))
        if len(self.axis_names) != spatial + 1:
            raise ValueError(
                f"axis_names must name t and every spatial column ({spatial + 1} names), "
                f"got {self.axis_names}"
            )
        ids = set(int(v) for v in np.unique(array[:, 0]))
        self.graph = _checked_graph(graph, ids)
        self.properties: dict[str, np.ndarray] = {}
        for key, values in (properties or {}).items():
            column = np.asarray(values)
            if column.ndim != 1 or len(column) != count:
                raise ValueError(f"property {key!r} must have one value per row ({count})")
            self.properties[str(key)] = column
        scale = [float(v) for v in (coordinate_scale if coordinate_scale is not None else [1.0] * spatial)]
        if len(scale) != spatial:
            raise ValueError(f"coordinate_scale needs one value per spatial axis ({spatial}), got {len(scale)}")
        if not all(np.isfinite(v) and v > 0 for v in scale):
            raise ValueError("coordinate_scale values must be positive and finite")
        self.coordinate_scale = scale
        if time_step is not None:
            time_step = float(time_step)
            if not np.isfinite(time_step) or time_step <= 0:
                raise ValueError("time_step must be positive and finite")
        self.time_step = time_step
        self.time_unit = str(time_unit or "frame")
        super().__init__(
            name=name,
            data=array,
            axis_labels=["Point", "Column"],
            view_modes=[ViewMode("Table", (0, 1))],
            display_levels=None,
            scale_unit=scale_unit,
            **kwargs,
        )
        self.metadata = dict(metadata or {})

    # -- what it holds -------------------------------------------------------

    @property
    def ndim_spatial(self) -> int:
        return int(self.tracks.shape[1]) - 2

    def track_ids(self) -> list[int]:
        """Every track id, sorted, as plain ints."""
        return [int(v) for v in np.unique(self.tracks[:, 0])]

    @property
    def n_tracks(self) -> int:
        return len(self.track_ids())

    @property
    def n_points(self) -> int:
        return int(self.tracks.shape[0])

    @property
    def n_divisions(self) -> int:
        """Tracks that are the parent of two or more others."""
        counts: dict[int, int] = {}
        for parents in self.graph.values():
            for parent in set(parents):
                counts[parent] = counts.get(parent, 0) + 1
        return sum(1 for n in counts.values() if n >= 2)

    @property
    def n_merges(self) -> int:
        """Tracks that have two or more parents."""
        return sum(1 for parents in self.graph.values() if len(set(parents)) >= 2)

    def digest_payload(self) -> np.ndarray:
        """What the provenance core hashes: the track rows."""
        return self.tracks

    def summary_text(self) -> str:
        """``12 tracks, 340 points, 2 divisions`` (merges only when there are any)."""
        parts = [
            _plural(self.n_tracks, "track"),
            _plural(self.n_points, "point"),
            _plural(self.n_divisions, "division"),
        ]
        if self.n_merges:
            parts.append(_plural(self.n_merges, "merge"))
        return ", ".join(parts)

    def list_summary(self) -> str | None:
        return f"tracks · {self.summary_text()}"

    def __repr__(self) -> str:
        return f"TracksResult({self.name!r}, {self.summary_text()})"

    def table_columns(self) -> list[str]:
        return ["track_id", *self.axis_names, *self.properties.keys()]

    def table_records(self) -> list[dict[str, Any]]:
        names = self.axis_names
        records = []
        for index in range(self.n_points):
            row = {"track_id": int(self.tracks[index, 0])}
            for axis, label in enumerate(names):
                row[label] = float(self.tracks[index, 1 + axis])
            for key, column in self.properties.items():
                value = column[index]
                row[key] = value.item() if hasattr(value, "item") else value
            records.append(row)
        return records

    def napari_scale(self) -> list[float]:
        """Layer scale: time per frame (1 when unknown), then every spatial scale."""
        return [float(self.time_step) if self.time_step else 1.0, *self.coordinate_scale]

    # -- saving ----------------------------------------------------------------

    def plan_save(self, path: Path, fmt: str):
        from imswitch.improcess.model.save_protocol import SavePlan, companion_json_path

        path = Path(path)
        if fmt == "csv":
            return SavePlan(path, fmt, (companion_json_path(path), _csv_sidecar_path(path)))
        return SavePlan(path, fmt)

    def write_files(self, plan, document) -> None:
        from imswitch.improcess.model.container_io import embed_document, open_container
        from imswitch.improcess.model.save_protocol import write_companion_json

        if plan.fmt == "csv":
            self._save_csv(plan.primary)
            write_companion_json(plan.primary, document)
            _csv_sidecar_path(plan.primary).write_text(
                json.dumps(self._description(), ensure_ascii=False), encoding="utf-8"
            )
        elif plan.fmt in ("hdf5", "zarr"):
            with open_container(plan.primary, plan.fmt, "w") as container:
                self.write_container(container)
                embed_document(container, document)
        else:
            raise ValueError(f"tracks support CSV, HDF5 or Zarr, got {plan.fmt!r}")

    def _description(self) -> dict[str, Any]:
        """Everything that is not a row: JSON, for the CSV sidecar and HDF5 attributes."""
        from imswitch.improcess.model.footprint import json_safe
        from imswitch.improcess.model.provenance import PROVENANCE_KEY

        return {
            "name": str(self.name),
            "axis_names": list(self.axis_names),
            "graph": {str(k): [int(p) for p in v] for k, v in self.graph.items()},
            "coordinate_scale": list(self.coordinate_scale),
            "scale_unit": str(self.scale_unit),
            "time_step": self.time_step,
            "time_unit": self.time_unit,
            # The graph is written as provenance by the protocol; not twice.
            "metadata": json_safe({k: v for k, v in self.metadata.items() if k != PROVENANCE_KEY}),
        }

    def _save_csv(self, path: Path) -> None:
        import csv

        columns = self.table_columns()
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            for record in self.table_records():
                writer.writerow({k: (repr(v) if isinstance(v, float) else v) for k, v in record.items()})

    def write_container(self, container) -> None:
        """The tracks in an open HDF5 file or Zarr store, the same in both:
        ``tracks`` as ``(N, 2 + D)``, one array per property under
        ``properties``, and everything that is not a row (graph, axes, scale,
        time step, metadata) as JSON text attributes."""
        from imswitch.improcess.model.container_io import array_names_for, write_marker

        write_marker(container, self, TRACKS_LAYOUT)
        container.write("tracks", self.tracks)
        group = container.group("properties")
        keys = list(self.properties)
        names = array_names_for([str(key) for key in keys])
        group.set_attr("columns", [str(key) for key in keys])
        group.set_attr("arrays", names)
        for key, name in zip(keys, names):
            group.write(name, np.asarray(self.properties[key]))
        for key, value in self._description().items():
            container.set_attr(key, json.dumps(value, ensure_ascii=False))

    @classmethod
    def read_container(cls, container, *, name: str = "") -> "TracksResult":
        """The tracks :meth:`write_container` wrote."""
        tracks, properties, description = _read_container(container)
        return cls._from_parts(name, tracks, properties, description)

    # -- loading ---------------------------------------------------------------

    @classmethod
    def load(cls, path) -> "TracksResult":
        """Read a file :meth:`save` wrote (HDF5, or CSV with its sidecar), with its provenance."""
        from imswitch.improcess.model.provenance import set_graph
        from imswitch.improcess.model.provenance_io import read_provenance

        path = Path(path)
        suffix = path.suffix.lower()
        if suffix in (".h5", ".hdf5", ".hdf", ".zarr"):
            from imswitch.improcess.model.container_io import open_container

            with open_container(path, "zarr" if suffix == ".zarr" else "hdf5", "r") as container:
                tracks, properties, description = _read_container(container)
        elif suffix == ".csv":
            tracks, properties, description = _read_csv(path)
        else:
            raise ValueError(f"cannot read tracks from {path.name}: use an HDF5, Zarr or CSV file")
        document = read_provenance(path)
        result = cls._from_parts(path.stem, tracks, properties, description)
        if document.graph is not None:
            set_graph(result, document.graph)
        uid = (document.artifact or {}).get("result_uid")
        if uid:
            result.result_uid = str(uid)
        return result

    @classmethod
    def _from_parts(cls, default_name, tracks, properties, description) -> "TracksResult":
        metadata = dict(description.get("metadata") or {})
        result = cls(
            description.get("name") or default_name,
            tracks,
            graph={int(k): v for k, v in (description.get("graph") or {}).items()},
            properties=properties,
            axis_names=description.get("axis_names"),
            coordinate_scale=description.get("coordinate_scale"),
            scale_unit=description.get("scale_unit") or "px",
            time_step=description.get("time_step"),
            time_unit=description.get("time_unit") or "frame",
            metadata=metadata,
        )
        return result


# --------------------------------------------------------------------------

def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _default_axis_names(spatial: int) -> list[str]:
    return ["t", "z", "y", "x"] if spatial == 3 else ["t", "y", "x"]


def _as_int(value, what: str) -> int:
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{what} must be an integer track id, got {value!r}")
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            pass
    raise ValueError(f"{what} must be an integer track id, got {value!r}")


def _checked_graph(graph: dict | None, ids: set[int]) -> dict[int, list[int]]:
    """``{child: [parents]}`` with int keys and values, every id a known track
    (a bare parent id is taken as a one-element list)."""
    checked: dict[int, list[int]] = {}
    for key, parents in (graph or {}).items():
        child = _as_int(key, "a graph key")
        if isinstance(parents, (int, np.integer)):
            parents = [parents]         # napari and ultrack also write one parent as a bare id
        if isinstance(parents, (str, bytes)) or not hasattr(parents, "__iter__"):
            raise ValueError(f"graph[{child}] must be a list of parent track ids, got {parents!r}")
        listed = [_as_int(p, f"a parent of track {child}") for p in parents]
        for track in (child, *listed):
            if track not in ids:
                raise ValueError(f"graph names track {track}, which has no rows in the tracks")
        checked[child] = listed
    return checked


def _csv_sidecar_path(primary: Path) -> Path:
    from imswitch.improcess.model.save_protocol import strip_format_suffix

    primary = Path(primary)
    return primary.with_name(strip_format_suffix(primary.name) + CSV_SIDECAR_SUFFIX)


def _read_container(container):
    tracks = np.asarray(container.read("tracks"))
    properties = {}
    if "properties" in container:
        group = container["properties"]
        names = group.array_names()
        keys = [str(key) for key in group.json_attr("columns", names)]
        arrays = [str(key) for key in group.json_attr("arrays", keys)]
        properties = {key: group.read(array) for key, array in zip(keys, arrays)}
        for key, column in properties.items():
            if column.dtype.kind == "U":
                properties[key] = column.astype(object)
    description = {}
    for key in container.attr_names():
        if key in ("provenance", "processing_history") or key.startswith("imswitch_") or key in (
                "result_uid", "dataset_uid", "coordinate_space_uid", "lineage", "kind"):
            continue
        value = container.json_attr(key)
        description[key] = value
    return tracks, properties, description


def _read_csv(path: Path):
    import csv

    sidecar = _csv_sidecar_path(path)
    if not sidecar.exists():
        raise ValueError(f"{path.name} has no {sidecar.name}: it carries the graph and scales")
    description = json.loads(sidecar.read_text(encoding="utf-8"))
    names = list(description["axis_names"])
    fixed = ["track_id", *names]
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        header = list(reader.fieldnames or [])
    if header[: len(fixed)] != fixed:
        raise ValueError(f"{path.name} does not start with the columns {fixed}")
    tracks = np.array([[float(row[c]) for c in fixed] for row in rows], dtype=np.float64).reshape(len(rows), len(fixed))
    properties = {}
    for key in header[len(fixed):]:
        properties[key] = _typed_column([row[key] for row in rows])
    return tracks, properties, description


def _typed_column(values: list[str]) -> np.ndarray:
    """A CSV column back to the narrowest type that holds every cell."""
    for convert, dtype in ((int, np.int64), (float, np.float64)):
        try:
            return np.asarray([convert(v) for v in values], dtype=dtype)
        except ValueError:
            continue
    if values and {v.lower() for v in values} <= {"true", "false"}:
        return np.asarray([v.lower() == "true" for v in values], dtype=bool)
    return np.asarray(values, dtype=object)


__all__ = ["TracksResult"]
