"""Colocalization processing result."""

from pathlib import Path

import h5py
import numpy as np

from imswitch.improcess.analysis.colocalization import ColocalizationAnalysis
from imswitch.improcess.model.plotting import PlotPayload, PlotSeries
from imswitch.improcess.model.result import ProcessingResult, ViewMode


class ColocalizationResult(ProcessingResult):
    """Result wrapper for colocalization tables."""

    kind = "table"

    _METRICS = [
        "pearson",
        "manders_m1",
        "manders_m2",
        "overlap_coefficient",
        "pixel_count",
        "mean_a",
        "mean_b",
    ]

    def __init__(self, name: str, analysis: ColocalizationAnalysis, params: dict | None = None):
        self.analysis = analysis
        self.params = params or {}
        data = np.array(
            [[float(row[metric]) for metric in self._METRICS] for row in analysis.rows()],
            dtype=np.float32,
        )
        if data.size == 0:
            data = np.empty((0, len(self._METRICS)), dtype=np.float32)
        super().__init__(
            name=name,
            data=data,
            axis_labels=["ROI", "Metric"],
            view_modes=[ViewMode("Table", (0, 1))],
            display_levels=None,
        )


    supported_formats = ("hdf5", "csv")

    def plan_save(self, path: Path, fmt: str):
        from imswitch.improcess.model.save_protocol import SavePlan, companion_json_path

        path = Path(path)
        if fmt == "csv":
            return SavePlan(path, fmt, (companion_json_path(path),))
        return SavePlan(path, fmt)

    def write_files(self, plan, document) -> None:
        from imswitch.improcess.model.save_protocol import embed_hdf5_path, write_companion_json

        if plan.fmt == "hdf5":
            self._save_hdf5(plan.primary)
            embed_hdf5_path(plan.primary, document)
        elif plan.fmt == "csv":
            self._save_text(plan.primary)
            write_companion_json(plan.primary, document)
        else:
            raise ValueError(f"{type(self).__name__} supports HDF5 or CSV/TXT, got {plan.fmt!r}")

    def table_records(self) -> list[dict]:
        """One row per analyzed region — the same projection used for export."""
        return self.analysis.rows()

    def table_columns(self) -> list[str]:
        rows = self.analysis.rows()
        return list(rows[0].keys()) if rows else []

    def plot_payloads(self) -> list[PlotPayload]:
        if self.analysis.scatter_a.size == 0:
            return []
        title = "Colocalization intensity scatter"
        if len(self.analysis.records) == 1:
            title = f"Colocalization: Pearson {self.analysis.records[0].pearson:.4g}"
        elif self.analysis.records:
            title = f"Colocalization intensity scatter ({len(self.analysis.records)} regions)"
        return [
            PlotPayload(
                title=title,
                x_label="Channel A intensity",
                y_label="Channel B intensity",
                series=[
                    PlotSeries(
                        name="Pixels",
                        x=self.analysis.scatter_a,
                        y=self.analysis.scatter_b,
                        kind="scatter",
                    )
                ],
                metadata=dict(self.analysis.metadata),
            )
        ]

    def _save_hdf5(self, path: Path) -> None:
        rows = self.analysis.rows()
        with h5py.File(str(path), "w") as h5:
            h5.attrs["region_count"] = len(rows)
            for key, value in {**self.analysis.metadata, **self.params}.items():
                # The ROI Manager's ROIs ride along in the parameters; they are
                # objects, not attributes. Their names are in the table.
                if value is not None and isinstance(value, (str, bytes, bool, int, float, np.generic)):
                    h5.attrs[str(key)] = value
            table = h5.create_group("records")
            for key in rows[0].keys() if rows else []:
                values = [row[key] for row in rows]
                if key in ("name", "bounds"):
                    dtype = h5py.string_dtype(encoding="utf-8")
                    table.create_dataset(key, data=np.array([str(v) for v in values], dtype=dtype))
                else:
                    table.create_dataset(key, data=np.asarray(values, dtype=np.float64))
            scatter = h5.create_group("scatter")
            scatter.create_dataset("a", data=self.analysis.scatter_a)
            scatter.create_dataset("b", data=self.analysis.scatter_b)

    def _save_text(self, path: Path) -> None:
        rows = self.analysis.rows()
        if not rows:
            Path(path).write_text("", encoding="utf-8")
            return
        fieldnames = list(rows[0].keys())
        with Path(path).open("w", encoding="utf-8") as fh:
            fh.write(",".join(fieldnames) + "\n")
            for row in rows:
                fh.write(",".join(str(row[key]) for key in fieldnames) + "\n")
