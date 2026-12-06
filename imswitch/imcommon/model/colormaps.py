"""The colormaps ImSwitch offers by name for image display.

One list for ImControl (a detector's default live colormap, ``colormap`` in
the setup file, and the Config Studio drop-down) and for ImProcess (its image
LUT choices). Pure Python: the config editor reads it without importing napari.

Every name resolves in an ImSwitch napari viewer: ``grayclip`` is registered
by :func:`imswitch.imcommon.view.guitools.naparitools.addNapariGrayclipColormap`,
the rest are napari's own, or are found by napari in vispy / matplotlib when
first asked for (``hot`` is one of those).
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
    ("viridis", "Viridis"),
    ("magma", "Magma"),
)

#: The names alone, for a setup file's ``colormap``.
COLORMAP_NAMES = tuple(name for name, _label in IMAGE_LUTS)

__all__ = ["DEFAULT_LIVE_COLORMAP", "IMAGE_LUTS", "COLORMAP_NAMES"]
