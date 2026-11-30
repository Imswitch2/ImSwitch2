"""The ``mockSample`` block: which specimen, and which devices move it.

A :class:`MockSample` names the specimen (a procedural ``preset`` with its
``seed``, or an ``image`` specimen, :mod:`.images`) and how the instrument
moves it under the optics: the scanners whose waveforms put the beam on it
(``axes``, in µm per volt -- the positioner's ``conversionFactor``) and the
z scanner that focuses (``zAxis``, with ``focusUm``, the z at which the
specimen's plane is in focus). Every detector that names the same specimen
images the same object: a camera, an APD and a PMT of one setup see the same
cells.

Its methods (:meth:`density`, :meth:`view`, :meth:`brightness`,
:meth:`texture`, :meth:`labels`) are the specimen's (:class:`.Specimen`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Tuple

import numpy as np

from .specimen import PRESETS, PSF_SIGMA_UM, Specimen, View, preset_specimen


@dataclass(frozen=True)
class MockSample:
    """The specimen, and which scanner devices move it under the optics.

    ``axes`` are ``(device, µm per volt)`` for the sample's x and y: the
    scanner waveforms are in volts, and the factor is the positioner's
    ``conversionFactor``. ``z_axis`` is the same for focus, when a z scanner
    is named (``"zAxis"``); ``focus_um`` is the z position at which the
    sample is in focus. ``image`` names an image specimen instead of the
    ``preset`` (``pixel_size_um``, ``center_um`` and ``tile`` override its
    manifest).
    """

    axes: Tuple[Tuple[str, float], ...] = ()
    seed: int = 0
    preset: str = 'cells'
    z_axis: Optional[Tuple[str, float]] = None
    focus_um: float = 0.0
    image: Optional[str] = None
    pixel_size_um: Optional[float] = None
    center_um: Optional[Tuple[float, float]] = None
    tile: Optional[bool] = None

    @classmethod
    def from_property(cls, value, require_axes: bool = True) -> Optional['MockSample']:
        """The ``mockSample`` manager property; None when absent.

        A point detector needs the scanner ``axes``; a camera, whose field
        follows a stage instead, does not (``require_axes=False``).
        """
        if value is None or value is False:
            return None
        if not isinstance(value, Mapping) or (
                (require_axes or 'axes' in value) and not isinstance(value.get('axes'), Mapping)):
            raise ValueError(
                'mockSample needs "axes": {"<x device>": <µm per V>, "<y device>": <µm per V>}'
            )
        axes = tuple((str(device), float(factor))
                     for device, factor in (value.get('axes') or {}).items())
        if (require_axes or axes) and (not 1 <= len(axes) <= 2
                                       or any(factor == 0 for _, factor in axes)):
            raise ValueError('mockSample "axes" names one or two devices with a non-zero µm per V')
        preset = str(value.get('preset', 'cells'))
        if preset not in PRESETS:
            raise ValueError(f'mockSample "preset" is one of {", ".join(PRESETS)}, not {preset!r}')
        z_axis = None
        zValue = value.get('zAxis')
        if zValue is not None:
            if not isinstance(zValue, Mapping) or len(zValue) != 1:
                raise ValueError('mockSample "zAxis" names one device: {"<z device>": <µm per V>}')
            (device, factor), = zValue.items()
            if float(factor) == 0:
                raise ValueError('mockSample "zAxis" needs a non-zero µm per V')
            z_axis = (str(device), float(factor))
        image = value.get('image')
        pixel = value.get('pixelSizeUm')
        center = value.get('centerUm')
        tile = value.get('tile')
        sample = cls(axes=axes, seed=int(value.get('seed', 0)), preset=preset,
                     z_axis=z_axis, focus_um=float(value.get('focusUm', 0.0)),
                     image=None if image is None else str(image),
                     pixel_size_um=None if pixel is None else float(pixel),
                     center_um=None if center is None else (float(center[0]), float(center[1])),
                     tile=None if tile is None else bool(tile))
        if sample.image is not None:
            sample.specimen          # an image that cannot be read is named at start-up
        return sample

    # ------------------------------------------------------------------
    # The specimen
    # ------------------------------------------------------------------

    @property
    def specimen(self) -> Specimen:
        """The specimen (built once per process, shared by every detector)."""
        if self.image is not None:
            from . import images
            return images.load(images.resolve(self.image), pixel_size_um=self.pixel_size_um,
                               center_um=self.center_um, tile=self.tile, seed=self.seed)
        return preset_specimen(self.preset, self.seed)

    def density(self, channel=None) -> np.ndarray:
        """Fluorophores per texel, scaled so the default view peaks at 1."""
        return self.specimen.density(channel)

    def labels(self) -> Tuple[np.ndarray, Tuple[str, ...]]:
        """The structure dominating each texel (uint8) and the structure names.

        Label 0 (``"none"``) is no structure: only background.
        """
        return self.specimen.labels()

    def view(self, psf, channel=None) -> View:
        """The sample under an excitation PSF (a sigma in µm, or a kernel).

        Cached: a few PSFs per sample stay in memory, and sigmas within 2 %
        share a view.
        """
        return self.specimen.view(psf, channel)

    def texture(self) -> np.ndarray:
        """The sample under the default PSF, background included, on its grid."""
        return self.specimen.texture()

    def brightness(self, x_um, y_um, sigma_um: float = PSF_SIGMA_UM,
                   channel=None) -> np.ndarray:
        """Relative brightness (background to about 1) at these positions."""
        return self.specimen.brightness(x_um, y_um, sigma_um, channel)

    def prepare(self) -> None:
        """Build the map and the default view (for a background thread)."""
        self.texture()


__all__ = ['MockSample']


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
