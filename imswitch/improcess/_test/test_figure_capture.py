"""Capturing what a napari ViewerModel shows into a FigureSpec."""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("napari")
from napari.components import ViewerModel  # noqa: E402

from imswitch.improcess.model.annotations import LINE, Annotation, AnnotationSet  # noqa: E402
from imswitch.improcess.model.figure_capture import (  # noqa: E402
    ANNOTATION_LAYER_ROLE_KEY,
    capture_viewer,
    current_plane,
)
from imswitch.improcess.model.figure_export import composite_rgba  # noqa: E402

PIXEL_UM = 0.25


def _viewer():
    viewer = ViewerModel()
    stack = np.zeros((3, 8, 10))
    for z in range(3):
        stack[z] = z * 10.0
    viewer.add_image(stack, name="ch1", colormap="green", contrast_limits=(0, 20),
                     scale=(1.0, PIXEL_UM, PIXEL_UM), metadata={"scale_unit": "um"})
    viewer.add_image(np.full((3, 8, 10), 5.0), name="ch2", colormap="magenta",
                     contrast_limits=(0, 10), blending="additive",
                     scale=(1.0, PIXEL_UM, PIXEL_UM))
    viewer.dims.axis_labels = ("Z", "Y", "X")
    return viewer


def test_capture_reads_the_displayed_plane_and_display_settings():
    viewer = _viewer()
    viewer.dims.set_current_step(0, 1)
    spec = capture_viewer(viewer)
    assert [layer.name for layer in spec.image_layers] == ["ch1", "ch2"]
    assert spec.pixel_size == (PIXEL_UM, PIXEL_UM)
    assert spec.unit == "µm"
    assert np.all(spec.image_layers[0].data == 10.0)
    assert spec.image_layers[1].blending == "additive"
    # green at 10/20 plus magenta at 5/10
    assert composite_rgba(spec)[0, 0, :3].tolist() == [128, 128, 128]


def test_capture_skips_hidden_layers_and_annotation_layers():
    viewer = _viewer()
    viewer.layers["ch2"].visible = False
    viewer.add_shapes([np.array([[0, 0], [1, 1]])], shape_type="line", name="ROIs")
    viewer.add_shapes([np.array([[0, 0], [1, 1]])], shape_type="line", name="Annotations",
                      metadata={ANNOTATION_LAYER_ROLE_KEY: "items"})
    spec = capture_viewer(viewer)
    assert [layer.name for layer in spec.image_layers] == ["ch1"]
    assert len(spec.vector_overlays) == 1
    assert capture_viewer(viewer, include_overlays=False).vector_overlays == []


def test_capture_includes_labels_as_a_raster_overlay():
    viewer = _viewer()
    labels = np.zeros((8, 10), dtype=int)
    labels[2:4, 2:4] = 1
    viewer.add_labels(labels, scale=(PIXEL_UM, PIXEL_UM), opacity=1.0)
    spec = capture_viewer(viewer)
    assert len(spec.raster_overlays) == 1
    rgba = spec.raster_overlays[0].rgba
    assert rgba[0, 0, 3] == 0.0 and rgba[2, 2, 3] > 0.0


def test_capture_filters_annotations_by_plane():
    viewer = _viewer()
    annotations = AnnotationSet(unit="µm", pixel_size=(PIXEL_UM, PIXEL_UM), plane_axes=("Y", "X"))
    annotations.items.append(Annotation(LINE, [(0, 0), (1, 1)]))
    annotations.items.append(Annotation(LINE, [(0, 0), (1, 1)], plane={"Z": 2}))
    viewer.dims.set_current_step(0, 0)
    assert current_plane(viewer) == {"Z": 0}
    assert len(capture_viewer(viewer, annotations=annotations).annotations) == 1
    viewer.dims.set_current_step(0, 2)
    assert len(capture_viewer(viewer, annotations=annotations).annotations) == 2


def test_capture_crops_to_the_camera_view():
    viewer = _viewer()
    viewer.camera.center = (0.0, 1.0, 1.25)
    viewer.camera.zoom = 100.0
    spec = capture_viewer(viewer, crop_to_view=True, canvas_size=(100, 100))
    r0, r1, c0, c1 = spec.crop
    # half a canvas = 0.5 µm = 2 pixels either side of the centre pixel (4, 5)
    assert (r0, r1, c0, c1) == (2, 7, 3, 8)


def test_capture_converts_annotation_units():
    viewer = _viewer()
    annotations = AnnotationSet(unit="nm", pixel_size=None, plane_axes=("Y", "X"))
    annotations.items.append(Annotation(LINE, [(500.0, 250.0), (1000.0, 750.0)]))
    spec = capture_viewer(viewer, annotations=annotations)
    assert spec.annotations[0].points[0] == pytest.approx((0.5, 0.25))
