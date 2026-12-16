"""The contrast widget must tolerate layers that are not images.

``NapariUpdateLevelsWidget`` iterates the whole selection, and the reconstruction
viewer can now hold a point-cloud layer alongside the image one. That layer
keeps a tuple of geometry arrays in ``data``, so asking it for ``.max()`` raised
``AttributeError: 'tuple' object has no attribute 'max'`` out of the button
handler and took the click with it.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("qtpy.QtWidgets")

from imswitch.imcommon.view.guitools.naparitools import (  # noqa: E402
    NapariUpdateLevelsWidget,
)


class _ImageLayer:
    def __init__(self, data):
        self.data = data
        self.contrast_limits = (0.0, 1.0)
        self.contrast_limits_range = (0.0, 1.0)


class _PointCloudLayer:
    """What napari-storm puts in the viewer: geometry, not an image."""

    def __init__(self):
        self.data = (np.zeros((4, 3)), np.ones((4, 3)), np.ones(4))


def _widget(layers):
    """The widget with only what these handlers touch."""
    instance = NapariUpdateLevelsWidget.__new__(NapariUpdateLevelsWidget)
    instance.viewer = SimpleNamespace(layers=SimpleNamespace(selection=layers))
    instance._minInput = SimpleNamespace(_text="", setText=lambda t: None, text=lambda: "")
    instance._maxInput = SimpleNamespace(_text="", setText=lambda t: None, text=lambda: "")
    return instance


def test_a_point_cloud_layer_is_skipped_rather_than_crashing():
    cloud = _PointCloudLayer()
    _widget([cloud])._on_update_levels()  # must not raise


def test_an_image_beside_a_point_cloud_still_gets_its_levels():
    image = _ImageLayer(np.arange(100, dtype=np.uint16).reshape(10, 10))
    _widget([_PointCloudLayer(), image])._on_update_levels()

    assert image.contrast_limits == (0, 101)
    assert image.contrast_limits_range == (0, 101)


def test_applying_a_manual_range_also_skips_non_image_layers():
    image = _ImageLayer(np.zeros((4, 4)))
    widget = _widget([_PointCloudLayer(), image])
    widget._minInput = SimpleNamespace(text=lambda: "5")
    widget._maxInput = SimpleNamespace(text=lambda: "42")

    widget._on_apply_range()  # must not raise

    assert image.contrast_limits == (5.0, 42.0)


def test_an_empty_image_layer_is_skipped():
    """min/max over nothing has no answer; skipping beats an exception."""
    empty = _ImageLayer(np.zeros((0, 0)))
    _widget([empty])._on_update_levels()

    assert empty.contrast_limits == (0.0, 1.0)


# -- the real widget on a real (model-only) napari viewer ----------------------

@pytest.fixture
def levels(qapp):
    napari = pytest.importorskip("napari")
    if not hasattr(napari, "components"):
        pytest.skip("napari is stubbed here")
    viewer = napari.components.ViewerModel()
    widget = NapariUpdateLevelsWidget(viewer)
    yield viewer, widget
    widget.close()


def _texts(widget):
    return widget._minInput.text(), widget._maxInput.text()


def test_the_boxes_show_the_limits_of_the_layer_not_zero_and_one(levels):
    """Set range with the boxes still at their initial 0 and 1 blanked a
    16-bit image; they now start from what the layer shows."""
    viewer, widget = levels
    layer = viewer.add_image(np.full((8, 8), 900, np.uint16), contrast_limits=(100, 950))
    assert _texts(widget) == ("100", "950")

    layer.contrast_limits = (0, 400)           # a new run's levels, napari's slider
    assert _texts(widget) == ("0", "400")


def test_auto_levels_reaches_the_image_when_the_roi_overlay_is_selected(levels):
    """Drawing a ROI leaves its shapes layer selected; Auto levels then did
    nothing at all."""
    viewer, widget = levels
    image = viewer.add_image(np.arange(64, dtype=np.uint16).reshape(8, 8),
                             contrast_limits=(0, 1))
    shapes = viewer.add_shapes(name="Viewer Tools")
    viewer.layers.selection = {shapes}

    widget._on_update_levels()

    assert tuple(image.contrast_limits) == (0, 65)
    assert _texts(widget) == ("0", "65")


def test_a_selected_image_is_the_only_one_levelled(levels):
    viewer, widget = levels
    first = viewer.add_image(np.full((4, 4), 10, np.uint16), contrast_limits=(0, 1))
    second = viewer.add_image(np.full((4, 4), 20, np.uint16), contrast_limits=(0, 1))
    viewer.layers.selection = {second}

    widget._on_update_levels()

    assert tuple(first.contrast_limits) == (0, 1)
    assert tuple(second.contrast_limits) == (0, 22)
