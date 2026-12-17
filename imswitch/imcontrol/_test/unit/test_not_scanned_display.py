"""How a pixel nothing was measured in (NaN) is drawn, and the ``hotgray`` map.

napari 0.7.1, probed here without a canvas (the offscreen platform has no
OpenGL, so no pixel is rendered; what is checked is everything up to the
shader): ``Colormap.nan_color`` exists, is **transparent** by default, and is
handed to vispy as ``bad_color``, which the colormap's shader applies to a NaN
sample. vispy's image shader passes NaN through gamma and clim for exactly
that. A 2-D layer shown in 3-D is still an image plane; a volume's shader uses
the same colormap function, but sampling blends a NaN with its neighbours (not
verifiable without a GL context). Nothing here writes -1 or 0 into data.
"""
import numpy as np
import pytest

pytest.importorskip("PyQt5")
pytest.importorskip("napari")

from napari.utils.colormaps import ensure_colormap
from napari.utils.colormaps.colormap_utils import _napari_cmap_to_vispy

from imswitch.imcommon.model import colormaps
from imswitch.imcommon.view.guitools import naparitools
from imswitch.imcontrol._test.unit._napari_model_viewer import imageControllerRig
from imswitch.imcontrol.view.widgets._napari_live_layers import NOT_SCANNED_METADATA_KEY

pytestmark = pytest.mark.nohardware


def _image(nan_columns=8, size=16):
    data = np.linspace(1.0, 100.0, size * size, dtype=np.float32).reshape(size, size)
    data[:, :nan_columns] = np.nan
    return data


def test_napari_draws_nan_transparent_unless_the_colormap_has_a_nan_color():
    hot = ensure_colormap('hot')
    mapped = hot.map(np.array([np.nan, 0.5]))
    assert mapped[0].tolist() == [0.0, 0.0, 0.0, 0.0]          # NaN: transparent
    assert mapped[1, 3] == 1.0
    naparitools.addNapariGrayclipColormap()
    hotgray = ensure_colormap('hotgray')
    assert hotgray.map(np.array([np.nan]))[0].tolist() == list(colormaps.NOT_SCANNED_COLOR)
    # the signal is exactly `hot`'s
    values = np.linspace(0, 1, 33)
    assert np.allclose(hotgray.map(values), hot.map(values))


def test_the_nan_colour_reaches_the_shader_for_images_and_volumes():
    naparitools.addNapariGrayclipColormap()
    vispy_map = _napari_cmap_to_vispy(ensure_colormap('hotgray'))
    assert tuple(vispy_map.bad_color.rgba) == colormaps.NOT_SCANNED_COLOR
    # vispy puts the NaN branch (with the colour) into the colormap's function,
    # which image and volume visuals both call
    assert 'NaN' in vispy_map.glsl_map and '0.5' in vispy_map.glsl_map
    plain = _napari_cmap_to_vispy(ensure_colormap('hot'))
    assert tuple(plain.bad_color.rgba) == (0.0, 0.0, 0.0, 0.0)


def test_hotgray_is_offered_and_resolves_to_a_nan_gray_hot():
    assert 'hotgray' in colormaps.COLORMAP_NAMES and 'hotgray' in dict(colormaps.IMAGE_LUTS)
    assert colormaps.NAN_COLORMAPS['hotgray'] == 'hot'
    assert colormaps.colormap_table('hotgray') is None     # napari's `hot`, not a table of ours


def test_a_layer_leaving_improcess_carries_the_nan_colour_with_it():
    from imswitch.improcess.model.napari_layers import portable_colormap
    spec = portable_colormap('hotgray')
    assert spec['name'] == 'hotgray' and spec['nan_color'] == list(colormaps.NOT_SCANNED_COLOR)
    assert ensure_colormap(spec).nan_color.tolist() == list(colormaps.NOT_SCANNED_COLOR)
    assert portable_colormap('hot') == 'hot'


# -- the live view ------------------------------------------------------------

@pytest.fixture
def rig(qapp):
    rig = imageControllerRig()
    rig.detectors['APDred']._trajectoryMode = True          # gridded trajectory images
    yield rig
    rig.widget.close()


def _colormap(rig, name='APDred'):
    return rig.widget.imgLayers[name].colormap


def test_a_live_image_with_unscanned_pixels_is_shown_hot_with_them_gray_and_unchanged(rig):
    data = _image()
    before = data.copy()
    rig.publish('APDred', data, None, (0.1, 0.1))
    layer = rig.widget.imgLayers['APDred']
    assert layer.colormap.name == 'hotgray'
    assert layer.colormap.nan_color.tolist() == list(colormaps.NOT_SCANNED_COLOR)
    assert np.array_equal(layer.data, before, equal_nan=True)       # NaN stays NaN, nothing written
    assert int(np.isnan(layer.data).sum()) == int(np.isnan(before).sum())
    assert np.nanmin(layer.data) > 0                                # no -1 / 0 marker


def test_a_scan_without_unscanned_pixels_gets_the_default_map_back(rig):
    rig.publish('APDred', np.ones((16, 16), np.float32), None, (0.1, 0.1))
    default = _colormap(rig).name
    rig.publish('APDred', _image(), None, (0.1, 0.1))
    assert _colormap(rig).name == 'hotgray'
    rig.publish('APDred', np.ones((16, 16), np.float32), None, (0.1, 0.1))
    assert _colormap(rig).name == default
    assert NOT_SCANNED_METADATA_KEY not in rig.widget.imgLayers['APDred'].metadata


def test_a_map_the_user_chose_is_not_replaced(rig):
    rig.publish('APDred', np.ones((16, 16), np.float32), None, (0.1, 0.1))
    rig.widget.imgLayers['APDred'].colormap = 'viridis'
    rig.publish('APDred', _image(), None, (0.1, 0.1))
    assert _colormap(rig).name == 'viridis'
    rig.widget.imgLayers['APDred'].colormap = 'hotgray'             # chosen by hand, kept
    rig.publish('APDred', np.ones((16, 16), np.float32), None, (0.1, 0.1))
    assert _colormap(rig).name == 'hotgray'


def test_the_gray_follows_visibility_and_the_2d_3d_switch(rig):
    rig.publish('APDred', _image(), None, (0.1, 0.1))
    layer = rig.widget.imgLayers['APDred']
    layer.visible = False                                           # the colour is the layer's own
    layer.visible = True
    for ndisplay in (3, 2, 3, 2):
        rig.viewer.dims.ndisplay = ndisplay
        layer = rig.widget.imgLayers['APDred']                      # rebuilt on ndim change
        assert layer.colormap.name == 'hotgray'
        assert int(np.isnan(layer.data).sum()) == 16 * 8
    rig.publish('APDred', _image(), None, (0.1, 0.1))
    assert _colormap(rig).name == 'hotgray'


def test_integer_images_are_not_looked_at(rig):
    rig.publish('APDred', np.ones((16, 16), np.uint16), None, (0.1, 0.1))
    assert _colormap(rig).name != 'hotgray'


def test_a_raster_with_nan_keeps_its_map(rig):
    """A TTL-gated raster has NaN too (pixels the laser skipped): it is no
    trajectory image, so its map is not switched."""
    rig.detectors['APDred']._trajectoryMode = False
    rig.publish('APDred', np.ones((16, 16), np.float32), None, (0.1, 0.1))
    default = _colormap(rig).name
    rig.publish('APDred', _image(), None, (0.1, 0.1))
    assert _colormap(rig).name == default != 'hotgray'


def test_a_trajectory_followed_by_a_raster_gets_its_map_back(rig):
    rig.publish('APDred', np.ones((16, 16), np.float32), None, (0.1, 0.1))
    default = _colormap(rig).name
    rig.publish('APDred', _image(), None, (0.1, 0.1))
    assert _colormap(rig).name == 'hotgray'
    rig.detectors['APDred']._trajectoryMode = False
    rig.publish('APDred', _image(), None, (0.1, 0.1))
    assert _colormap(rig).name == default
