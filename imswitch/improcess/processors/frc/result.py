"""FRC processing result."""

from pathlib import Path

import numpy as np

from imswitch.improcess.analysis.frc import FRCAnalysis
from imswitch.improcess.model.plotting import PlotPayload, PlotSeries
from imswitch.improcess.model.result import ProcessingResult, ViewMode


class FRCResult(ProcessingResult):
    """Result wrapper for Fourier ring correlation curves."""

    kind = "curve"
    #: The resolution is the answer FRC is run for; the curve is how it was
    #: obtained. It belongs in the Results table, not only in the plot title.
    publishes_table_rows = True

    def __init__(self, name: str, analysis: FRCAnalysis, params: dict):
        self.analysis = analysis
        self.params = params

        cutoff = np.full_like(analysis.frequency, np.nan, dtype=np.float64)
        if np.isfinite(analysis.cutoff_frequency):
            cutoff[:] = analysis.cutoff_frequency
        data = np.stack([analysis.frc, analysis.threshold, cutoff], axis=0).astype(np.float32)

        super().__init__(
            name=name,
            data=data,
            axis_labels=["C", "Frequency"],
            view_modes=[ViewMode("Curves", (0, 1))],
            display_levels=None,
        )

    def table_columns(self) -> list[str]:
        return [
            "source",
            "kind",
            "mode",
            "resolution",
            "resolution_unit",
            "cutoff_frequency",
            "frequency_unit",
            "window",
        ]

    def table_records(self) -> list[dict]:
        """One row: the measured resolution and how it was measured."""
        analysis = self.analysis
        return [
            {
                "source": self.name,
                "kind": "frc",
                "mode": str(self.params.get("mode", "")),
                "resolution": float(analysis.resolution),
                "resolution_unit": str(analysis.resolution_unit),
                "cutoff_frequency": float(analysis.cutoff_frequency),
                "frequency_unit": str(analysis.frequency_unit),
                "window": str(self.params.get("window", "")),
            }
        ]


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

    def plot_payloads(self) -> list[PlotPayload]:
        series = [
            PlotSeries(
                name="FRC",
                x=self.analysis.frequency,
                y=self.analysis.frc,
                kind="line",
            ),
            PlotSeries(
                name="1/7 threshold",
                x=self.analysis.frequency,
                y=self.analysis.threshold,
                kind="line",
                style={"pen": "y"},
            ),
        ]
        if np.isfinite(self.analysis.cutoff_frequency):
            series.append(
                PlotSeries(
                    name="Cutoff",
                    x=np.array([self.analysis.cutoff_frequency, self.analysis.cutoff_frequency]),
                    y=np.array([0.0, 1.0]),
                    kind="line",
                    style={"pen": "r"},
                )
            )

        title = "FRC"
        if np.isfinite(self.analysis.resolution):
            title = f"FRC resolution: {self.analysis.resolution:.4g} {self.analysis.resolution_unit}"

        return [
            PlotPayload(
                title=title,
                x_label=f"Spatial frequency ({self.analysis.frequency_unit})",
                y_label="Correlation",
                series=series,
                metadata={
                    "resolution": self.analysis.resolution,
                    "resolution_unit": self.analysis.resolution_unit,
                    "cutoff_frequency": self.analysis.cutoff_frequency,
                    **self.analysis.metadata,
                },
            )
        ]

    def write_container(self, container) -> None:
        """The curve and its numbers in an open HDF5 file or Zarr store:
        ``frequency``, ``frc`` and ``threshold`` as arrays, the resolution,
        the cutoff and the parameters as attributes. The graph and the
        Results row are written as well (``plots``, ``table``), which is what
        the file reopens from."""
        from imswitch.improcess.model.measurement_result import write_measurement

        container.write("frequency", self.analysis.frequency)
        container.write("frc", self.analysis.frc)
        container.write("threshold", self.analysis.threshold)
        container.set_attrs({
            "cutoff_frequency": self.analysis.cutoff_frequency,
            "resolution": self.analysis.resolution,
            "frequency_unit": self.analysis.frequency_unit,
            "resolution_unit": self.analysis.resolution_unit,
        })
        written = set(container.attr_names())
        for key, value in self.params.items():
            container.set_attr(str(key), value)
            written.add(str(key))
        for key, value in self.analysis.metadata.items():
            if value is None:
                continue
            attr_key = str(key)
            if attr_key in written:
                attr_key = f"frc_{attr_key}"
            container.set_attr(attr_key, value)
        write_measurement(container, self)

    def _save_text(self, path: Path) -> None:
        table = np.column_stack([self.analysis.frequency, self.analysis.frc, self.analysis.threshold])
        np.savetxt(
            str(path),
            table,
            delimiter=",",
            header=f"frequency,frc,threshold; resolution={self.analysis.resolution} {self.analysis.resolution_unit}",
        )
