"""
ImSwitch HDF5 metadata → SNOUTY deskew parameters.

Extracts geometry and scan parameters from DataObj.attrs (the merged dict of
HDF5 root attributes + dataset attributes) and returns a dict consumable by
DeskewProcessor constructors.
"""

import logging
from typing import Any

import numpy as np

_logger = logging.getLogger(__name__)

# ImProcess defaults, originally based on Mini_Recon.
DEFAULT_PARAMS = {
    "c_px": 100.0,              # nm
    "alpha_deg": 30.0,          # degrees
    "dy": 210.0,                # nm
    "sample_vx_size": 200.0,    # nm
    "camera_offset": 100.0,     # ADU
    "flip_data": False,
    "cycles": 1,
    "planes_in_cycle": 1,
    "restack": True,
}


def recorded_snouty_geometry(data_obj: Any) -> tuple[int, int, int | None] | None:
    """``(cycles, planes_in_cycle, timepoints)`` from the resolved layout.

    One code path decides the loop structure for both the combined-array case,
    where the recording carries a ``time`` loop, and the split case, where each
    file or group holds one timepoint and time lives in the partition instead.
    The split case returns 1 timepoint for the array in hand, so the two
    storage modes reconstruct to the same coordinates.

    ``None`` when the source cannot describe itself, which leaves the widget
    and attribute values in charge.
    """
    from imswitch.imcommon.model.acquisition_layout import (
        UnconsumedLoopError,
        select_loops,
    )

    resolved = getattr(data_obj, "acquisition_layout", None)
    layout = getattr(resolved, "layout", None)
    if layout is None or getattr(resolved, "confidence", None) == "low":
        return None
    authoritative = bool(getattr(resolved, "is_authoritative", False))
    try:
        selected = select_loops(
            layout,
            consumer="SNOUTY restack",
            roles={"cycle": "cycle", "plane": "plane", "time": "time"},
            required=("cycle", "plane"),
        )
    except UnconsumedLoopError as error:
        # A declared layout this path cannot restack is refused; an inferred
        # one is declined so the widget and attribute values stay in charge.
        if authoritative:
            raise ValueError(str(error)) from error
        return None
    if selected is None:
        return None
    # restack_interleaved reads frames as plane-fastest within each cycle
    # (``block[plane::planes_in_cycle]``), so the plane loop must sit
    # immediately inside the cycle loop; counts alone cannot tell.
    kinds = [loop.kind for loop in layout.event_loops]
    if kinds.index("plane") != kinds.index("cycle") + 1:
        message = (
            "SNOUTY restacking assumes the plane loop immediately inside the "
            f"cycle loop, but this layout orders its loops {kinds}"
        )
        if authoritative:
            raise ValueError(message)
        _logger.warning("%s; leaving the widget values in charge", message)
        return None
    return selected.count("cycle"), selected.count("plane"), selected.count("time")


def _camera_pixel_um(attrs: dict[str, Any], detector: str | None) -> tuple[str, float] | None:
    """``(key, µm)`` of the camera pixel of the detector the data was recorded
    with. ``Detector:<name>:[Param:]Camera pixel size`` (scalar) is preferred
    to ``Detector:<name>:Pixel size`` (``[z, y, x]``: the last element, x).
    With several detectors the named one is used, never the first found."""
    from imswitch.improcess.reconstructors.input_metadata import choose_detector

    for last in ("camera pixel size", "pixel size"):
        found: dict[str, tuple[str, float]] = {}
        for key, value in attrs.items():
            parts = str(key).split(":")
            if len(parts) >= 3 and parts[0].lower() == "detector" and parts[-1].lower() == last:
                try:
                    micrometres = float(np.asarray(value, dtype=float).flat[-1])
                except (TypeError, ValueError, IndexError) as exc:
                    _logger.debug("  c_px: could not convert %r=%r: %s", key, value, exc)
                    continue
                if np.isfinite(micrometres) and micrometres > 0:
                    found.setdefault(parts[1], (str(key), micrometres))
        chosen = choose_detector(found, detector, "camera pixel size")
        if chosen is not None:
            return chosen
    return None


def snouty_file_values(attrs: dict[str, Any], data_obj: Any = None) -> dict[str, tuple[Any, str]]:
    """``{parameter: (value, where it came from)}`` for the SNOUTY parameters
    the input's metadata provides: ``c_px`` (nm), ``dy`` (nm), ``cycles``,
    ``planes_in_cycle``. Sparse: a parameter the input does not give is absent.

    The one lookup of the parameter panel, ``prepare_params`` of a headless
    run and :func:`snouty_param_overrides_from_attrs`, so what the panel shows
    is what a run uses. ``data_obj`` names the detector (its dataset) and
    supplies the resolved acquisition layout, which decides cycles and planes
    over the raw ``MS-RESOLFT_Scan`` attributes.

    ``ScanStage:positive_direction`` is deliberately not interpreted here:
    stage direction and the deskew processor's plane-order flip are separate
    concepts.
    """
    from imswitch.improcess.reconstructors.input_metadata import detector_name_for

    attrs = dict(attrs or {})
    found: dict[str, tuple[Any, str]] = {}
    _logger.debug("snouty_file_values: inspecting %d attribute keys", len(attrs))

    pixel = _camera_pixel_um(attrs, detector_name_for(data_obj, attrs))
    if pixel is not None:
        found["c_px"] = (pixel[1] * 1000.0, pixel[0])   # µm → nm

    for param, key, convert, scale in (
        ("dy", "MS-RESOLFT_Scan:cycleStepSizeUm", float, 1000.0),    # µm → nm
        ("cycles", "MS-RESOLFT_Scan:cycleSteps", int, 1),
        ("planes_in_cycle", "MS-RESOLFT_Scan:roSteps", int, 1),
    ):
        raw = attrs.get(key)
        if raw is None:
            continue
        try:
            found[param] = (convert(raw) * scale, key)
        except (TypeError, ValueError) as exc:
            _logger.debug("  %s: could not convert %r: %s", param, raw, exc)

    if data_obj is not None:
        recorded = recorded_snouty_geometry(data_obj)
        if recorded is not None:
            cycles, planes_in_cycle, _timepoints = recorded
            found["cycles"] = (cycles, "acquisition layout")
            found["planes_in_cycle"] = (planes_in_cycle, "acquisition layout")

    # A dict as the only argument is read by logging as the %(name)s mapping.
    _logger.debug("snouty_file_values: resolved from file: %s", list(found.items()))
    return found


FILE_PARAMS = ("c_px", "dy", "cycles", "planes_in_cycle")


def snouty_param_overrides_from_attrs(attrs: dict[str, Any], data_obj: Any = None) -> dict[str, Any]:
    """Only the SNOUTY parameters explicitly represented in ``attrs``
    (:func:`snouty_file_values` without the sources). Keeping it sparse
    prevents absent metadata from resetting values to application defaults."""
    return {key: value for key, (value, _source) in snouty_file_values(attrs, data_obj).items()}


def snouty_prepare_params(reconstructor: Any, data_obj: Any, params: dict | None) -> dict:
    """``prepare_params`` of both SNOUTY plugins: the parameters the input
    gives (:func:`snouty_file_values`, what the panel shows) fill the ones the
    user did not write; a written one wins, as everywhere."""
    from imswitch.improcess.reconstructors.base import params_from_attrs

    cache: dict[str, Any] = {}

    def lookup(key):
        def get(data, attrs):
            if "found" not in cache:
                cache["found"] = snouty_file_values(attrs, data)
            return cache["found"].get(key, (None,))[0]
        return get

    return params_from_attrs(reconstructor, data_obj, params, FILE_PARAMS,
                             lookup={key: lookup(key) for key in FILE_PARAMS})


def snouty_params_from_attrs(attrs: dict[str, Any]) -> dict[str, Any]:
    """
    Extract SNOUTY deskew parameters from ImSwitch HDF5 attributes.

    Args:
        attrs: DataObj.attrs dict (merged root + dataset HDF5 attributes)

    Returns:
        Parameter dict with keys: c_px, alpha_deg, dy, sample_vx_size,
        camera_offset, flip_data, cycles, planes_in_cycle, restack.
        Missing keys are filled with the ImProcess defaults.  Dataset-change
        handling uses :func:`snouty_param_overrides_from_attrs` directly so
        missing metadata does not reset values in the widget.

    Examples:
        >>> attrs = {"Detector:Cam:Param:Camera pixel size": 0.108}
        >>> snouty_params_from_attrs(attrs)
        {'c_px': 108.0, 'alpha_deg': 30.0, ...}
    """
    params = DEFAULT_PARAMS.copy()
    params.update(snouty_param_overrides_from_attrs(attrs))
    _logger.debug(
        "snouty_params_from_attrs: final params: "
        "c_px=%.1f nm  alpha_deg=%.1f°  dy=%.1f nm  sample_vx=%.1f nm  "
        "camera_offset=%.1f ADU  flip=%s  cycles=%d  planes/cycle=%d",
        params["c_px"], params["alpha_deg"], params["dy"], params["sample_vx_size"],
        params["camera_offset"], params["flip_data"],
        params["cycles"], params["planes_in_cycle"],
    )

    return params


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
