"""The shared colormap list and the tables ImSwitch defines itself."""
import pytest

from imswitch.imcommon.model import colormaps

#: Rec. 601 luma weights, the luminance the bipolar maps are matched in.
LUMA = (0.299, 0.587, 0.114)
#: The middle of a 256-entry table lies between two entries; each is this
#: close to the centre colour (one step of a ramp that is at most 1 per half).
CENTRE_TOLERANCE = 0.02
NEW_NAMES = ("hotcyan", "hotmagenta", "bipolarblack", "bipolarwhite")


def luma(rgb):
    return sum(w * c for w, c in zip(LUMA, rgb))


def close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


@pytest.mark.parametrize("name", NEW_NAMES)
def test_new_maps_are_offered_everywhere(name):
    assert name in colormaps.COLORMAP_NAMES
    assert name in dict(colormaps.IMAGE_LUTS)
    from imswitch.improcess.model.luts import IMAGE_LUTS
    assert name in dict(IMAGE_LUTS)
    assert len(set(colormaps.COLORMAP_NAMES)) == len(colormaps.COLORMAP_NAMES)


@pytest.mark.parametrize("name", NEW_NAMES)
def test_tables_have_256_rgb_entries_in_range(name):
    table = colormaps.colormap_table(name)
    assert len(table) == 256
    assert all(len(rgb) == 3 and all(0.0 <= c <= 1.0 for c in rgb) for rgb in table)


@pytest.mark.parametrize("name, mid", [("hotcyan", (0, 1, 1)), ("hotmagenta", (1, 0, 1))])
def test_hot_maps_run_black_colour_white_with_rising_luminance(name, mid):
    table = colormaps.colormap_table(name)
    assert close(table[0], (0, 0, 0)) and close(table[-1], (1, 1, 1))
    nearest = min(table, key=lambda rgb: sum((a - b) ** 2 for a, b in zip(rgb, mid)))
    assert close(nearest, mid, 0.01)  # the saturated colour is reached ...
    assert 100 < table.index(nearest) < 156  # ... around the middle
    lumas = [luma(rgb) for rgb in table]
    assert all(b >= a for a, b in zip(lumas, lumas[1:]))


@pytest.mark.parametrize("name, centre, negative, positive", [
    ("bipolarblack", (0, 0, 0), (0.0, 0.70, 1.0), (1.0, 0.385, 0.0)),
    ("bipolarwhite", (1, 1, 1), (0.10, 0.35, 0.75), (0.80, 0.12, 0.10)),
])
def test_bipolar_maps_have_their_centre_and_symmetric_luminance(name, centre, negative, positive):
    table = colormaps.colormap_table(name)
    assert close(table[0], negative) and close(table[-1], positive)
    assert close(table[127], centre, CENTRE_TOLERANCE)
    assert close(table[128], centre, CENTRE_TOLERANCE)
    lumas = [luma(rgb) for rgb in table]
    assert all(abs(lumas[i] - lumas[-1 - i]) < 0.01 for i in range(128))
    # equal end luma is what makes it symmetric; interpolation keeps it
    assert abs(lumas[0] - lumas[-1]) < 0.01
    assert name in colormaps.BIPOLAR_COLORMAPS


def test_bipolar_luminance_is_linear_towards_the_centre():
    for name in colormaps.BIPOLAR_COLORMAPS:
        lumas = [luma(rgb) for rgb in colormaps.colormap_table(name)]
        steps = [b - a for a, b in zip(lumas[:128], lumas[1:128])]
        assert all(s * steps[0] >= 0 for s in steps)  # one direction to the centre


def test_grayclip_table_clips_red_and_unknown_names_have_no_table():
    table = colormaps.colormap_table("grayclip")
    assert len(table) == 256 and close(table[-1], (1, 0, 0)) and close(table[255 // 2], (0.5,) * 3, 0.01)
    assert colormaps.colormap_table("hot") is None
    assert colormaps.colormap_table("no such map") is None


def test_the_new_maps_register_with_napari_and_unknown_names_still_fail():
    from napari.utils.colormaps import ensure_colormap
    from imswitch.imcommon.view.guitools import naparitools

    naparitools.addNapariGrayclipColormap()
    for name in NEW_NAMES:
        cmap = ensure_colormap(name)
        assert cmap.name == name and len(cmap.colors) == 256
    with pytest.raises((KeyError, ValueError)):
        ensure_colormap("hotcyann")


def test_a_layer_leaving_improcess_carries_the_table_of_a_custom_map():
    from imswitch.improcess.model.napari_layers import portable_colormap

    assert portable_colormap("grayclip") == "gray"
    assert portable_colormap("hot") == "hot"
    spec = portable_colormap("bipolarwhite")
    assert spec["name"] == "bipolarwhite" and len(spec["colors"]) == 256
