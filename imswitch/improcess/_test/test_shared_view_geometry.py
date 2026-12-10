"""Shared semantic views for the embedded and separate result displays."""
from types import SimpleNamespace

import numpy as np

from imswitch.improcess.model.result import DisplayLayerSpec, ViewMode
from imswitch.improcess.model.view_geometry import view_modes_for_result, transpose_display_layers


def test_component_layer_uses_semantic_axes_not_parent_rank():
    parent = SimpleNamespace(axis_labels=["T", "Base", "Z", "Y", "X"],
                             view_modes=[ViewMode("Standard", (0, 1, 2, 3, 4))])
    data = np.arange(2 * 3 * 4 * 5).reshape(2, 3, 4, 5)
    layer = DisplayLayerSpec("signal", data, ["T", "Z", "Y", "X"],
                             axis_scales=[1, 2, 3, 4])
    mode = next(m for m in view_modes_for_result(parent) if m.name == "Left")
    layers, order = transpose_display_layers(parent, [layer], mode)
    assert order == (0, 3, 1, 2)
    assert layers[0].axis_labels == ["T", "X", "Z", "Y"]
    assert layers[0].axis_scales == [1, 4, 2, 3]
    np.testing.assert_array_equal(layers[0].data, data.transpose(0, 3, 1, 2))
    assert layer.axis_labels == ["T", "Z", "Y", "X"]


def test_2d_and_explicit_modes_are_unchanged():
    mode = ViewMode("Standard", (0, 1))
    assert view_modes_for_result(SimpleNamespace(axis_labels=["Y", "X"], view_modes=[mode])) == [mode]
    modes = [ViewMode("XY", (0, 1, 2)), ViewMode("XZ", (1, 0, 2))]
    assert view_modes_for_result(SimpleNamespace(axis_labels=["Z", "Y", "X"], view_modes=modes)) == modes
