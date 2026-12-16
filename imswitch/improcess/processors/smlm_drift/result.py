"""Drift-corrected localization result carrying the estimated drift.

The drift is kept twice over: as the per-frame trace that is plotted, and --
from a correction that has one (COMET, *Apply drift from…*) -- as the
:class:`~imswitch.improcess.analysis.smlm_comet.DriftModel` it was evaluated
from. Either way :meth:`DriftCorrectedLocalizationResult.drift_as_model`
gives a model, so the drift can be saved (:meth:`save_drift`) and applied to
another table (the ``smlm-drift-apply`` processor).
"""

from __future__ import annotations

import numpy as np

from imswitch.improcess.model.localization_result import LocalizationResult
from imswitch.improcess.model.plotting import PlotPayload, PlotSeries


class DriftCorrectedLocalizationResult(LocalizationResult):
    """A LocalizationResult plus the per-frame drift that was subtracted."""

    def __init__(
        self,
        name,
        locs,
        *,
        drift_frames: np.ndarray,
        drift_x_nm: np.ndarray,
        drift_y_nm: np.ndarray,
        drift_z_nm: np.ndarray | None = None,
        drift_model=None,
        **kwargs,
    ):
        self.drift_frames = np.asarray(drift_frames)
        self.drift_x_nm = np.asarray(drift_x_nm, dtype=np.float64)
        self.drift_y_nm = np.asarray(drift_y_nm, dtype=np.float64)
        #: Axial drift, only from a correction that estimated one (COMET on
        #: a 3D table); the lateral-only correction leaves it None.
        self.drift_z_nm = (
            None if drift_z_nm is None else np.asarray(drift_z_nm, dtype=np.float64)
        )
        #: The model the trace was evaluated from (window drifts, anchor,
        #: interpolation), or None when the correction only made a trace.
        self.drift_model = drift_model
        super().__init__(name, locs, **kwargs)

    # -- the drift as an object -------------------------------------------

    def drift_as_model(self):
        """The drift as a :class:`~imswitch.improcess.analysis.smlm_comet.DriftModel`.

        The stored model when the correction kept one; else one that
        reproduces the per-frame trace (linear between frames, held at the
        ends), which is what the cross-correlation correction subtracted.
        """
        from imswitch.improcess.analysis.smlm_comet import DriftModel

        if self.drift_model is not None:
            return self.drift_model
        if len(self.drift_frames) == 0:
            raise ValueError(f"'{self.name}' carries no drift trace")
        return DriftModel.from_trace(
            self.drift_frames,
            self.drift_x_nm,
            self.drift_y_nm,
            self.drift_z_nm,
            provenance={
                "source": "ImSwitch2",
                "method": str(self.metadata.get("drift_method", "cross-correlation")),
                "result": str(self.name),
            },
        )

    def save_drift(self, path):
        """Write the drift to ``path``: napari-storm drift HDF5 (``.h5``) or Picasso ``.txt``.

        The Picasso file is in camera pixels (this result's pixel size), one
        row per frame from frame 0 to the last frame of the table, and has a
        z column only for a 3D table.
        """
        from imswitch.improcess.analysis.smlm_comet import save_drift

        last = int(self.drift_frames[-1]) if len(self.drift_frames) else 0
        if self.count:
            last = max(last, int(self.locs.frame.max()))
        return save_drift(
            self.drift_as_model(),
            path,
            pixel_size_nm=self.pixel_size_nm,
            n_frames=last + 1,
            with_z=self.drift_z_nm is not None,
        )

    def plot_payloads(self) -> list[PlotPayload]:
        drift_payload = PlotPayload(
            title="Estimated drift",
            x_label="Frame",
            y_label="Drift (nm)",
            series=[
                PlotSeries(
                    name="X drift",
                    x=self.drift_frames,
                    y=self.drift_x_nm,
                    kind="line",
                ),
                PlotSeries(
                    name="Y drift",
                    x=self.drift_frames,
                    y=self.drift_y_nm,
                    kind="line",
                ),
                *(
                    [
                        PlotSeries(
                            name="Z drift",
                            x=self.drift_frames,
                            y=self.drift_z_nm,
                            kind="line",
                        )
                    ]
                    if self.drift_z_nm is not None
                    else []
                ),
            ],
        )
        return [drift_payload, *super().plot_payloads()]


__all__ = ["DriftCorrectedLocalizationResult"]
