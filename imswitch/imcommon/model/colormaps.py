"""The colormaps ImSwitch offers by name for image display.

One list for ImControl (a detector's default live colormap, ``colormap`` in
the setup file, and the Config Studio drop-down) and for ImProcess (its image
LUT choices). Pure Python: the config editor reads it without importing napari.

Every name resolves in an ImSwitch napari viewer: ``grayclip`` and the maps
defined in this module (:data:`CUSTOM_COLORMAP_POINTS`) are registered by
:func:`imswitch.imcommon.view.guitools.naparitools.addNapariGrayclipColormap`,
the rest are napari's own, or are found by napari in vispy / matplotlib when
first asked for (``hot`` is one of those).

The maps of our own are defined numerically here, as control points turned
into 256-entry tables, so they do not depend on a matplotlib name being
present, and :func:`colormap_table` hands the same table to any other
consumer (figure export, plugins). No imports: the config editor reads this
module without importing numpy or napari.
"""

#: The colormap of a live layer whose detector configures none: gray, with
#: saturated pixels shown red.
DEFAULT_LIVE_COLORMAP = "grayclip"

#: ``(napari colormap name, label)``, in the order they are offered.
IMAGE_LUTS = (
    ("grayclip", "Gray"),
    ("gray", "Gray ramp"),
    ("red", "Red"),
    ("green", "Green"),
    ("blue", "Blue"),
    ("cyan", "Cyan"),
    ("magenta", "Magenta"),
    ("yellow", "Yellow"),
    ("hot", "Hot"),
    ("hotgray", "Hot, not scanned gray"),
    ("hotcyan", "Hot cyan"),
    ("hotmagenta", "Hot magenta"),
    ("viridis", "Viridis"),
    ("magma", "Magma"),
    ("bipolarblack", "Bipolar, black centre"),
    ("bipolarwhite", "Bipolar, white centre"),
)

#: The names alone, for a setup file's ``colormap``.
COLORMAP_NAMES = tuple(name for name, _label in IMAGE_LUTS)

#: Maps that are another map with a colour for NaN (a pixel nothing was
#: measured in): ``name -> base map``. The values are coloured exactly as the
#: base; only NaN shows in :data:`NOT_SCANNED_COLOR`. The data is never
#: changed. napari draws NaN through the colormap's ``nan_color``.
NAN_COLORMAPS = {"hotgray": "hot"}

#: The colour of a pixel that was not scanned (RGBA, 0..1).
NOT_SCANNED_COLOR = (0.5, 0.5, 0.5, 1.0)

#: Entries in every table made by :func:`colormap_table`.
TABLE_SIZE = 256

#: Names of the bipolar (diverging) maps, for signed data: zero sits at the
#: middle of the table and the two signs have the same luminance.
BIPOLAR_COLORMAPS = ("bipolarblack", "bipolarwhite")

#: ``name -> ((position 0..1, (r, g, b) 0..1), ...)``: the maps we define
#: ourselves; the table linearly interpolates between the points.
#:
#: * ``hotcyan`` / ``hotmagenta``: ImageJ's Cyan Hot / Magenta Hot. Black up to
#:   the saturated colour at the middle, then the other channels fill in to white.
#: * ``bipolarblack``: blue-cyan (negative) <- black (zero) -> orange (positive).
#:   The two ends have the same luma (0.299 R + 0.587 G + 0.114 B = 0.525), so
#:   the map is symmetric in luminance; blue vs orange stays apart for the
#:   common colour-vision deficiencies. Good on a dark background.
#: * ``bipolarwhite``: blue (negative) <- white (zero) -> red (positive), ends
#:   with the same luma (0.321), for print. Blue vs red/orange as above.
CUSTOM_COLORMAP_POINTS = {
    "hotcyan": (
        (0.0, (0.0, 0.0, 0.0)),
        (0.5, (0.0, 1.0, 1.0)),
        (1.0, (1.0, 1.0, 1.0)),
    ),
    "hotmagenta": (
        (0.0, (0.0, 0.0, 0.0)),
        (0.5, (1.0, 0.0, 1.0)),
        (1.0, (1.0, 1.0, 1.0)),
    ),
    "bipolarblack": (
        (0.0, (0.0, 0.70, 1.0)),
        (0.5, (0.0, 0.0, 0.0)),
        (1.0, (1.0, 0.385, 0.0)),
    ),
    "bipolarwhite": (
        (0.0, (0.10, 0.35, 0.75)),
        (0.5, (1.0, 1.0, 1.0)),
        (1.0, (0.80, 0.12, 0.10)),
    ),
}

#: Plain ramps from black to a colour, for the single-channel names.
_RAMP_ENDS = {
    "gray": (1.0, 1.0, 1.0),
    "grayclip": (1.0, 1.0, 1.0),
    "red": (1.0, 0.0, 0.0),
    "green": (0.0, 1.0, 0.0),
    "blue": (0.0, 0.0, 1.0),
    "cyan": (0.0, 1.0, 1.0),
    "magenta": (1.0, 0.0, 1.0),
    "yellow": (1.0, 1.0, 0.0),
}

#: ``grayclip``'s last entry: saturated pixels are shown in this colour.
_CLIP_COLOR = (1.0, 0.0, 0.0)


def _interpolate(points, size):
    table = []
    for i in range(size):
        t = i / (size - 1)
        for (t0, c0), (t1, c1) in zip(points, points[1:]):
            if t <= t1:
                f = (t - t0) / (t1 - t0)
                table.append(tuple(a + f * (b - a) for a, b in zip(c0, c1)))
                break
    return table


def colormap_table(name):
    """The RGB table (``TABLE_SIZE`` ``(r, g, b)`` tuples, 0..1) of ``name``.

    Defined for our own maps and the plain ramps; ``None`` for any other name
    (``hot``, ``viridis``, ... are napari's / matplotlib's to resolve).
    """
    if name in CUSTOM_COLORMAP_POINTS:
        return _interpolate(CUSTOM_COLORMAP_POINTS[name], TABLE_SIZE)
    if name in _RAMP_ENDS:
        table = _interpolate(((0.0, (0.0, 0.0, 0.0)), (1.0, _RAMP_ENDS[name])), TABLE_SIZE)
        if name == "grayclip":
            table[-1] = _CLIP_COLOR
        return table
    return None


__all__ = [
    "NAN_COLORMAPS", "NOT_SCANNED_COLOR", "DEFAULT_LIVE_COLORMAP", "IMAGE_LUTS", "COLORMAP_NAMES", "TABLE_SIZE",
    "BIPOLAR_COLORMAPS", "CUSTOM_COLORMAP_POINTS", "colormap_table",
]
