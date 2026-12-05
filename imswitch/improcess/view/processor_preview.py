"""The ephemeral layer a processor panel draws its preview in.

One 2-D layer over the image it describes, named ``Preview: <processor>``,
created and updated on the GUI thread only. It is not a result: it never
reaches the results list, is never saved and records no provenance; the panel
removes it on Clear, when the selected result or the plane on screen changes,
and when it runs for real.
"""

from __future__ import annotations

import numpy as np

#: Overlay opacity of a labels/mask preview; an image preview is opaque so it
#: can be compared with the original by toggling its visibility.
LABELS_PREVIEW_OPACITY = 0.5
IMAGE_PREVIEW_OPACITY = 1.0
#: Name of a processor's preview layer.
PREVIEW_LAYER_NAME_FORMAT = "Preview: {name}"
#: Metadata key marking a layer as a preview, for anything scanning layers.
PREVIEW_METADATA_KEY = "improcess_preview"


class PreviewLayer:
    """The one ephemeral layer a processor panel shows its preview in.

    Added on the GUI thread only, over the image layer it describes (same
    scale and translate, 2-D), and the previously active layer is made active
    again so the preview never becomes what other tools measure. It is not a
    result: nothing lists, saves or records it.
    """

    def __init__(self, viewer, name: str):
        self._viewer = viewer
        self.name = name

    def layer(self):
        try:
            for layer in self._viewer.layers:
                if getattr(layer, "name", None) == self.name:
                    return layer
        except Exception:
            pass
        return None

    def show(self, data, *, labels: bool, scale, translate, colormap=None, metadata=None):
        """Draw ``data`` (2-D), replacing the previous preview."""
        metadata = {PREVIEW_METADATA_KEY: True, **(metadata or {})}
        existing = self.layer()
        if existing is not None and self._isLabels(existing) != bool(labels):
            self.remove()
            existing = None
        if existing is not None:
            existing.data = data
            existing.scale = list(scale)
            existing.translate = list(translate)
            if not labels:
                limits = _contrast(data)
                if limits is not None:
                    existing.contrast_limits = limits
            existing.metadata = metadata
            return existing
        try:
            previous = self._viewer.layers.selection.active
        except Exception:
            previous = None
        if labels:
            layer = self._viewer.add_labels(
                np.asarray(data).astype(np.int32, copy=False),
                name=self.name,
                scale=list(scale),
                translate=list(translate),
                opacity=LABELS_PREVIEW_OPACITY,
                metadata=metadata,
            )
        else:
            kwargs = {}
            limits = _contrast(data)
            if limits is not None:
                kwargs["contrast_limits"] = limits
            if colormap:
                kwargs["colormap"] = colormap
            layer = self._viewer.add_image(
                data,
                name=self.name,
                scale=list(scale),
                translate=list(translate),
                opacity=IMAGE_PREVIEW_OPACITY,
                blending="translucent",
                metadata=metadata,
                **kwargs,
            )
        if previous is not None:
            try:
                self._viewer.layers.selection.active = previous
            except Exception:
                pass
        return layer

    def remove(self) -> bool:
        layer = self.layer()
        if layer is None:
            return False
        try:
            self._viewer.layers.remove(layer)
        except Exception:
            return False
        return True

    @staticmethod
    def _isLabels(layer) -> bool:
        return type(layer).__name__ == "Labels"


def _contrast(data):
    values = np.asarray(data, dtype=float)
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return None
    low, high = float(finite.min()), float(finite.max())
    if high <= low:
        high = low + 1.0
    return (low, high)


__all__ = [
    "IMAGE_PREVIEW_OPACITY",
    "LABELS_PREVIEW_OPACITY",
    "PREVIEW_LAYER_NAME_FORMAT",
    "PREVIEW_METADATA_KEY",
    "PreviewLayer",
]
