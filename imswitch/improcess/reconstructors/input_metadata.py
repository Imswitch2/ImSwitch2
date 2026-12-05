"""What an input's metadata says about a parameter.

One function decides, for the parameter panel and for a headless run alike,
which value an input gives a parameter: the panel shows it and
``prepare_params`` uses it when the user did not write the parameter, so the
two never differ for the same input.
"""

from __future__ import annotations

import numpy as np

from imswitch.imcommon.model import initLogger

_logger = initLogger("InputMetadata")


def _positive(value):
    try:
        number = float(np.asarray(value, dtype=float).flat[-1])
    except (TypeError, ValueError, IndexError):
        return None
    return number if np.isfinite(number) and number > 0 else None


def _detector_pixel_sizes(attrs) -> dict[str, tuple[str, float]]:
    """``{detector name: (key, nm)}`` for every ``Detector:<name>:Pixel size``
    (micrometres, ``[z, y, x]``: the last element, x)."""
    found = {}
    for key, raw in dict(attrs).items():
        text = str(key)
        if text.lower().startswith("detector:") and text.lower().endswith(":pixel size"):
            name = text[len("Detector:"):-len(":Pixel size")]
            value = _positive(raw)
            if name and value is not None:
                found[name] = (text, 1000.0 * value)
    return found


def choose_detector(found: dict, detector: str | None, what: str = "value"):
    """The entry of ``found`` (``{detector name: entry}``) for the detector the
    data was recorded with. ``detector`` names it; when it matches none (or
    is not given) a file with exactly one detector gives that one's, and a
    file with several gives nothing, never "the first found"."""
    if detector and detector in found:
        return found[detector]
    if len(found) == 1:
        return next(iter(found.values()))
    if found:
        _logger.info("%s: the file holds it for several detectors (%s) and the recording's detector is "
                     "%r; none is used", what, ", ".join(sorted(found)), detector)
    return None


def detector_name_for(data_obj=None, attrs=None) -> str | None:
    """The detector a data item was recorded with (its dataset name), or ``None``."""
    from imswitch.improcess.reconstructors.monalisa.session_registry import detector_identity

    name = detector_identity(data_obj, dict(attrs if attrs is not None else (getattr(data_obj, "attrs", None) or {})))
    return None if name == "unknown" else name


def pixel_size_from_attrs(attrs, *, detector: str | None = None,
                          result_only: bool = False) -> tuple[float | None, str]:
    """``(nm, where it came from)`` for the image pixel an input declares, or
    ``(None, "")``. Nothing is converted beyond micrometres to nanometres.

    In order:

    1. ``pixel_size_nm``: what an upstream step such as a deskew wrote;
    2. ``monalisa:camera_pixel_nm``, ``camera_pixel_nm``, ``ome:PhysicalSizeX``;
    3. ``Detector:<name>:Pixel size``, of the detector the data was recorded
       with: ``detector`` names it. With several detectors in the file, the
       one named is used and never "the first found"; when ``detector``
       matches none (or is not given) a file with exactly one detector gives
       that one's, and a file with several gives nothing.

    ``element_size_um`` is deliberately not a source: ImControl writes it
    for every kind of recording, and for a scan-driven one it is the scan
    step, not a camera pixel, which the file cannot tell apart.

    ``result_only`` stops after ``pixel_size_nm``: for a reconstructor whose
    default (0) means "worked out from the scan geometry", which a recording's
    nominal pixel must not replace.
    """
    attrs = dict(attrs or {})
    value = _positive(attrs.get("pixel_size_nm"))
    if value is not None:
        return value, "pixel_size_nm"
    if result_only:
        return None, ""
    for key in ("monalisa:camera_pixel_nm", "camera_pixel_nm"):
        value = _positive(attrs.get(key))
        if value is not None:
            return value, key
    value = _positive(attrs.get("ome:PhysicalSizeX"))
    if value is not None:
        return 1000.0 * value, "ome:PhysicalSizeX"
    chosen = choose_detector(_detector_pixel_sizes(attrs), detector, "pixel size")
    if chosen is not None:
        key, nm = chosen
        return nm, key
    return None, ""


def pixel_size_for_input(data_obj, attrs=None, *, result_only: bool = False) -> tuple[float | None, str]:
    """:func:`pixel_size_from_attrs` for a data item: its attributes and the
    detector it was recorded with. The one entry point of panel and headless run."""
    attrs = dict(attrs if attrs is not None else (getattr(data_obj, "attrs", None) or {}))
    return pixel_size_from_attrs(attrs, detector=detector_name_for(data_obj, attrs), result_only=result_only)
