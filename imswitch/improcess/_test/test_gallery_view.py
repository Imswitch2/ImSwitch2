"""The slice gallery: the plane on screen and the next ones beside it.

The layout and the tile contents are checked on the Qt-free model; the
napari side on a ``ViewerModel`` (no canvas, which cannot be built offscreen).
"""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.model.gallery import (  # noqa: E402
    GALLERY_SIZES,
    compose_montage,
    extract_tiles,
    gallery_layout,
    tile_planes,
)


def _stack(count=7, height=4, width=5):
    """Plane ``i`` is filled with ``i + 1`` (0 stays free for empty tiles)."""
    return np.stack([np.full((height, width), index + 1, np.uint16) for index in range(count)])


def test_the_layout_table():
    assert GALLERY_SIZES == (2, 3, 4, 6, 8, 12, 16, 25)
    assert {size: gallery_layout(size) for size in GALLERY_SIZES} == {
        2: (2, 1), 3: (3, 1), 4: (2, 2), 6: (3, 2),
        8: (4, 2), 12: (4, 3), 16: (4, 4), 25: (5, 5),
    }
    assert gallery_layout(1) == (1, 1)
    with pytest.raises(ValueError):
        gallery_layout(5)


def test_tiles_run_left_to_right_top_to_bottom_and_stay_empty_past_the_end():
    data = _stack()
    planes, indices = extract_tiles(data, [5, 0, 0], 0, [1, 2], 4)
    assert indices == [5, 6, None, None]
    montage = compose_montage(planes, 4, (4, 5))
    assert montage.shape == (8, 10)
    assert montage[0, 0] == 6 and montage[0, 5] == 7
    assert montage[4, 0] == 0 and montage[4, 5] == 0
    assert tile_planes(0, 3, 6) == [0, 1, 2, None, None, None]


def test_a_lazy_stack_reads_only_the_visible_planes():
    class Lazy:
        def __init__(self, array):
            self.array, self.shape, self.dtype, self.ndim = array, array.shape, array.dtype, array.ndim
            self.reads = []

        def __getitem__(self, key):
            self.reads.append(key)
            return self.array[key]

    lazy = Lazy(_stack(count=100))
    planes, _ = extract_tiles(lazy, [10, 0, 0], 0, [1, 2], 6)
    assert len(lazy.reads) == 6
    assert [int(plane[0, 0]) for plane in planes] == [11, 12, 13, 14, 15, 16]


@pytest.fixture
def viewer():
    from napari.components import ViewerModel

    return ViewerModel()


def _gallery(viewer, data, **kwargs):
    from imswitch.improcess.view.gallery_view import GalleryView

    layer = viewer.add_image(data, name="img", scale=(0.5, 0.1, 0.1),
                             metadata={"axis_labels": ["Z", "Y", "X"]}, **kwargs)
    viewer.dims.set_current_step(0, 0)
    return layer, GalleryView(viewer)


def test_stepping_the_slider_shifts_the_gallery_by_one(viewer):
    layer, gallery = _gallery(viewer, _stack())
    gallery.setTiles(6)
    assert gallery.tilePlanes == [0, 1, 2, 3, 4, 5]
    assert gallery.layer.data.shape == (8, 15)
    assert tuple(gallery.layer.scale) == (0.1, 0.1)
    viewer.dims.set_current_step(0, 1)
    assert gallery.tilePlanes == [1, 2, 3, 4, 5, 6]
    assert gallery.layer.data[0, 0] == 2
    viewer.dims.set_current_step(0, 4)
    assert gallery.tilePlanes == [4, 5, 6, None, None, None]
    assert not layer.visible  # the gallery stands in for the image


def test_the_gallery_follows_the_contrast_and_colormap(viewer):
    layer, gallery = _gallery(viewer, _stack())
    gallery.setTiles(2)
    layer.contrast_limits = (2, 5)
    layer.colormap = "magma"
    assert tuple(gallery.layer.contrast_limits) == (2, 5)
    assert gallery.layer.colormap.name == "magma"
    assert viewer.layers.selection.active is layer


def test_off_restores_the_single_view(viewer):
    layer, gallery = _gallery(viewer, _stack())
    center, zoom = tuple(viewer.camera.center), viewer.camera.zoom
    gallery.setTiles(16)
    gallery.setTiles(1)
    assert [item.name for item in viewer.layers] == ["img"]
    assert layer.visible
    assert tuple(viewer.camera.center) == center and viewer.camera.zoom == zoom
    np.testing.assert_array_equal(layer.data, _stack())  # a pure view


def test_a_2d_image_has_no_gallery(viewer):
    from imswitch.improcess.view.gallery_view import GalleryView

    layer = viewer.add_image(np.zeros((4, 5)), name="flat")
    gallery = GalleryView(viewer)
    gallery.setTiles(4)
    assert gallery.layer is None and layer.visible


def test_screenshot_of_a_gallery_of_six(viewer, qtbot):
    path = os.environ.get("GALLERY_SCREENSHOT")
    if not path:
        pytest.skip("set GALLERY_SCREENSHOT to write the gallery's picture")
    from qtpy import QtGui

    yy, xx = np.mgrid[0:64, 0:64]
    data = np.stack([
        ((np.hypot(yy - 32, xx - 32) < 4 + 4 * index) * (50 + 20 * index)).astype(np.uint16)
        for index in range(8)
    ])
    _layer, gallery = _gallery(viewer, data)
    viewer.dims.set_current_step(0, 3)
    gallery.setTiles(6)
    montage = gallery.layer.data.astype(float)
    low, high = gallery.layer.contrast_limits
    grey = np.clip((montage - low) / max(high - low, 1) * 255, 0, 255).astype(np.uint8)
    grey = np.ascontiguousarray(np.kron(grey, np.ones((3, 3), np.uint8)))
    image = QtGui.QImage(grey.data, grey.shape[1], grey.shape[0], grey.shape[1],
                         QtGui.QImage.Format_Grayscale8).convertToFormat(QtGui.QImage.Format_RGB32)
    painter = QtGui.QPainter(image)
    for tile, plane in enumerate(gallery.tilePlanes):
        row, column = divmod(tile, 3)
        rect = (column * 192, row * 192, 191, 191)
        painter.setPen(QtGui.QColor("#7ee0b8" if tile == 0 else "#3a3f4b"))
        painter.drawRect(*rect)
        if plane is not None:
            painter.setPen(QtGui.QColor("white"))
            painter.drawText(rect[0] + 4, rect[1] + 14, f"Z {plane}")
    painter.end()
    image.save(path)
