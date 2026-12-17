"""Colocalization processing result."""

from pathlib import Path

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


    supported_formats = ("hdf5", "zarr", "csv")

    def plan_save(self, path: Path, fmt: str):
        from imswitch.improcess.model.save_protocol import SavePlan, companion_json_path

        path = Path(path)
        if fmt == "csv":
            return SavePlan(path, fmt, (companion_json_path(path),))
        return SavePlan(path, fmt)

    def write_files(self, plan, document) -> None:
        from imswitch.improcess.model.save_protocol import write_companion_json

        if plan.fmt in ("hdf5", "zarr"):
            from imswitch.improcess.model.container_io import embed_document, open_container

            with open_container(plan.primary, plan.fmt, "w") as container:
                self.write_container(container)
                embed_document(container, document)
        elif plan.fmt == "csv":
            self._save_text(plan.primary)
            write_companion_json(plan.primary, document)
        else:
            raise ValueError(
                f"{type(self).__name__} supports HDF5, Zarr or CSV/TXT, got {plan.fmt!r}"
            )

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

    def write_container(self, container) -> None:
        """The table and the scatter in an open HDF5 file or Zarr store: one
        array per column under ``records``, the plotted pixel pairs under
        ``scatter``, the parameters as attributes. The graph and the table
        are written in the shared layout as well (``plots``, ``table``),
        which is what the file reopens from."""
        from imswitch.improcess.model.measurement_result import write_measurement

        rows = self.analysis.rows()
        container.set_attr("region_count", len(rows))
        # The ROI Manager's ROIs ride along in the parameters; they are
        # objects, not attributes. Their names are in the table.
        container.set_attrs({
            str(key): value for key, value in {**self.analysis.metadata, **self.params}.items()
            if value is not None and isinstance(value, (str, bytes, bool, int, float, np.generic))
        })
        table = container.group("records")
        for key in rows[0].keys() if rows else []:
            values = [row[key] for row in rows]
            if key in ("name", "bounds"):
                table.write(key, np.array([str(v) for v in values], dtype=str))
            else:
                table.write(key, np.asarray(values, dtype=np.float64))
        scatter = container.group("scatter")
        scatter.write("a", self.analysis.scatter_a)
        scatter.write("b", self.analysis.scatter_b)
        write_measurement(container, self)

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
