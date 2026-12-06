"""The Segmentation panel's preview computation, runnable on any thread.

The panel snapshots the plane on screen and its settings on the GUI thread and
hands them to :class:`SegmentationPreview` through the shared preview path
(``sigPreviewRequested`` -> ``ResultProcessorController.previewProcessor``),
which calls :meth:`SegmentationPreview.apply` on a worker thread. Everything
here is numpy: the overlay layer and the histogram plot are drawn by the panel,
on the GUI thread, from the :class:`SegmentationPreviewOutput` that comes back.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from imswitch.improcess.analysis.segmentation import SegmentationAnalysis, segment_image

#: The histogram of the pixels a preview considered: at most this many bins,
#: at least this many, and about one bin per this many pixels in between.
HISTOGRAM_MAX_BINS = 256
HISTOGRAM_MIN_BINS = 16
HISTOGRAM_PIXELS_PER_BIN = 32

#: ``segment_image`` keyword arguments a preview passes through.
SEGMENT_KEYS = (
    "threshold_method",
    "threshold_value",
    "min_area",
    "smooth_sigma",
    "background_radius",
    "morphology_radius",
    "fill_holes",
    "clear_border",
    "local_block_size",
    "local_offset",
    "watershed_min_distance",
)


@dataclass(frozen=True)
class SegmentationPreviewOutput:
    """What a preview found, for the panel to draw."""

    analysis: SegmentationAnalysis
    #: The overlay's pixels: labels, or a 0/1 mask (``preview_mode``).
    preview_data: np.ndarray
    preview_mode: str
    #: ``(counts, edges)`` of the pixels considered, or None when there were none.
    histogram: tuple | None


def preview_data_for_analysis(analysis: SegmentationAnalysis, preview_mode: str) -> np.ndarray:
    """The overlay's pixels for ``preview_mode`` (``"mask"`` or ``"labels"``)."""
    if preview_mode == "mask":
        mask = analysis.binary_mask if analysis.binary_mask is not None else analysis.mask
        return np.asarray(mask, dtype=np.uint8)
    return np.asarray(analysis.labels)


def histogram_of(image, considered=None) -> tuple | None:
    """``(counts, edges)`` of the finite pixels considered, or None."""
    values = np.asarray(image, dtype=float)
    if considered is not None:
        values = np.where(considered, values, np.nan)
    values = values.ravel()
    values = values[np.isfinite(values)]
    if values.size == 0:
        return None
    bins = min(HISTOGRAM_MAX_BINS, max(HISTOGRAM_MIN_BINS, values.size // HISTOGRAM_PIXELS_PER_BIN))
    return np.histogram(values, bins=bins)


class SegmentationPreview:
    """One preview: segment a snapshot of the plane with the panel's settings.

    Not a registered processor (nothing publishes it); it has the shape the
    preview runner calls, ``apply(input, params)``. ``considered`` is the mask
    of pixels the region restriction kept (None: the whole plane).
    """

    id = "segmentation-preview"
    name = "Segmentation preview"

    def __init__(self, preview_mode: str = "labels", considered=None):
        self.preview_mode = preview_mode
        self.considered = considered

    def apply(self, image, params: dict) -> SegmentationPreviewOutput:
        kwargs = {key: params[key] for key in SEGMENT_KEYS if key in params}
        analysis = segment_image(image, **kwargs)
        return SegmentationPreviewOutput(
            analysis=analysis,
            preview_data=preview_data_for_analysis(analysis, self.preview_mode),
            preview_mode=self.preview_mode,
            histogram=histogram_of(image, self.considered),
        )


__all__ = [
    "HISTOGRAM_MAX_BINS",
    "HISTOGRAM_MIN_BINS",
    "HISTOGRAM_PIXELS_PER_BIN",
    "SEGMENT_KEYS",
    "SegmentationPreview",
    "SegmentationPreviewOutput",
    "histogram_of",
    "preview_data_for_analysis",
]
