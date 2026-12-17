"""Right-click points go through a layer's whole world transform.

A registered or placed layer carries an affine (rotation, shear), not only
scale and translate; converting with scale/translate alone put a camera ROI
or a measurement in the wrong place on such a layer.
"""

from types import SimpleNamespace

import numpy as np
import pytest

napari_layers = pytest.importorskip("napari.layers")

from imswitch.imcommon.model.viewer_actions import GestureContext, worldToData  # noqa: E402


def _image(**kwargs):
    return napari_layers.Image(np.zeros((100, 200)), **kwargs)


def test_scale_and_translate_still_work():
    layer = _image(scale=(2.0, 2.0), translate=(10.0, 20.0))
    assert worldToData(layer, (30.0, 60.0)) == pytest.approx((10.0, 20.0))


def test_a_rotated_layer_maps_back_to_its_own_pixels():
    layer = _image(rotate=90)
    # napari's own answer for the same world point is the reference.
    world = tuple(layer.data_to_world((10.0, 40.0)))
    assert GestureContext('point', [world], layer=layer).toData(world) == pytest.approx((10.0, 40.0))


def test_an_affine_layer_maps_back_to_its_own_pixels():
    affine = np.array([[1.0, 0.3, 5.0], [0.0, 1.0, -7.0], [0.0, 0.0, 1.0]])
    layer = _image(affine=affine)
    world = tuple(layer.data_to_world((12.0, 33.0)))
    assert worldToData(layer, world) == pytest.approx((12.0, 33.0))


def test_a_stand_in_layer_without_world_to_data_uses_scale_and_translate():
    layer = SimpleNamespace(scale=(0.5, 0.5), translate=(1.0, 1.0))
    assert worldToData(layer, (2.0, 3.0)) == pytest.approx((2.0, 4.0))


def test_the_layer_under_the_pointer_is_chosen():
    from imswitch.imcommon.view.guitools.viewer_gestures import topImageLayer

    left = _image(name="left")
    right = _image(name="right", translate=(0.0, 500.0))
    viewer = SimpleNamespace(layers=[left, right], dims=SimpleNamespace(point=(0.0, 0.0)))

    assert topImageLayer(viewer, (50.0, 50.0)) is left
    assert topImageLayer(viewer, (50.0, 550.0)) is right
    # Off every layer: the topmost visible one, as before.
    assert topImageLayer(viewer, (50.0, 5000.0)) is right
    assert topImageLayer(viewer) is right
