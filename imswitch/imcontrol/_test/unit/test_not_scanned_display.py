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
