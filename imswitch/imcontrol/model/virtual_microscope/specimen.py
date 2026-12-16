"""The specimen: what is in front of the objective, independent of how it is
imaged.

A :class:`Specimen` is one or more *channels* -- the stains -- each a map of
fluorophores per texel on a common grid in µm, with the fluorophore that
stains it (:mod:`.fluorophores`) and the height of its plane. It also records
which structure dominates each texel (:meth:`Specimen.labels`), so
per-structure properties can be looked up without redrawing it.

Specimens come from:

* the procedural presets (:mod:`.presets`): ``cells``, ``filaments``,
  ``beads``, ``resolution``;
* images (:mod:`.images`): a PNG or TIFF -- or several, one per stain --
  with a pixel size, optionally described by a JSON manifest; the bundled
  ones and a user folder are searched by name;
* arrays, from a script (:meth:`Specimen.from_arrays`).

Brightness is relative: each channel is scaled so that it peaks at its
``brightness`` (1 by default; 1 - :data:`BACKGROUND` for a preset) under the
default PSF (sigma :data:`PSF_SIGMA_UM`); :data:`BACKGROUND` is a uniform
autofluorescence on top. :meth:`Specimen.view` is the specimen under a
peak-normalised excitation PSF -- Gaussian, or any :class:`Kernel` (a STED
effective PSF, a structured illumination envelope) -- cached for the process
within a memory budget and looked up bilinearly. Peak-normalised means a
point emitter at the centre of the focus reads the same under any PSF, and an
extended structure reads brighter under a wider one, as it does.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Dict, Hashable, Optional, Sequence, Tuple

import numpy as np

from . import presets as _presets
from .presets import FIELD_HALF_UM, PRESETS, PSF_SIGMA_UM, TEXEL_UM

#: Brightness outside any structure, relative to the brightest structure.
BACKGROUND = 0.03
#: FWHM over sigma of a Gaussian.
FWHM_PER_SIGMA = 2.0 * math.sqrt(2.0 * math.log(2.0))

#: Memory the cached views may take together, bytes.
VIEW_CACHE_BYTES = 320 * 2 ** 20
#: Views of a wider PSF than this many texels are blurred on a coarser grid.
_COARSE_ABOVE_TEXELS = 6.0
#: Gaussian views whose sigmas differ by less than this factor are the same.
SIGMA_QUANTUM = 1.02

_specimens: Dict[Hashable, 'Specimen'] = {}
_views: 'OrderedDict[Hashable, View]' = OrderedDict()
_cacheLock = threading.Lock()


# ----------------------------------------------------------------------
# Views
# ----------------------------------------------------------------------

@dataclass(eq=False)
class View:
    """A channel (or the sum of them) under one PSF, on a grid of its own.

    ``values[row, col]`` is at ``x = origin_x_um + col * texel_um``,
    ``y = origin_y_um + row * texel_um``. Lookups are bilinear; outside the
    grid they read 0, or wrap around for a tiled specimen.
    """

    values: np.ndarray          # (rows, cols) float32 (complex64 for an envelope)
    texel_um: float
    origin_x_um: float
    origin_y_um: float
    sigma_um: float = 0.0
    wrap: bool = False
    #: ``values`` plus the background, made once (:meth:`Specimen.texture`).
    texture: Optional[np.ndarray] = None

    @property
    def origin_um(self) -> float:
        """The x origin (the same as y for the square procedural field)."""
        return self.origin_x_um

    @property
    def extent_um(self) -> Tuple[float, float, float, float]:
        """``(x0, x1, y0, y1)`` of the texel centres."""
        rows, cols = self.values.shape
        return (self.origin_x_um, self.origin_x_um + (cols - 1) * self.texel_um,
                self.origin_y_um, self.origin_y_um + (rows - 1) * self.texel_um)

    def sample(self, x_um, y_um) -> np.ndarray:
        """Bilinear lookup at these positions (any shape; broadcast)."""
        rows, cols = self.values.shape
        scale = 1.0 / self.texel_um
        c = (np.asarray(x_um, dtype=np.float64) - self.origin_x_um) * scale
        r = (np.asarray(y_um, dtype=np.float64) - self.origin_y_um) * scale
        c, r = np.broadcast_arrays(c, r)
        shape = c.shape
        c, r = c.ravel(), r.ravel()
        c0 = np.floor(c)
        r0 = np.floor(r)
        fc = c - c0
        fr = r - r0
        flat = self.values.ravel()
        if rows < 2 or cols < 2:
            # Nothing to interpolate between: the one row or column there is.
            r0 = np.clip(r0, 0, rows - 1).astype(np.intp)
            c0 = np.clip(c0, 0, cols - 1).astype(np.intp)
            return np.take(flat, r0 * cols + c0).reshape(shape)
        if self.wrap:
            c0 = np.mod(c0, cols).astype(np.intp)
            r0 = np.mod(r0, rows).astype(np.intp)
            c1 = c0 + 1
            c1[c1 == cols] = 0
            r1 = r0 + 1
            r1[r1 == rows] = 0
            top = np.take(flat, r0 * cols + c0)
            top = top + fc * (np.take(flat, r0 * cols + c1) - top)
            bottom = np.take(flat, r1 * cols + c0)
            bottom = bottom + fc * (np.take(flat, r1 * cols + c1) - bottom)
            return (top + fr * (bottom - top)).reshape(shape)
        inside = (c0 >= 0) & (c0 < cols - 1) & (r0 >= 0) & (r0 < rows - 1)
        index = r0.astype(np.intp) * cols + c0.astype(np.intp)
        allInside = bool(inside.all())
        if not allInside:
            index[~inside] = 0
        top = np.take(flat, index)
        top = top + fc * (np.take(flat, index + 1) - top)
        bottom = np.take(flat, index + cols)
        bottom = bottom + fc * (np.take(flat, index + cols + 1) - bottom)
        out = top + fr * (bottom - top)
        if not allInside:
            out[~inside] = 0.0
        return out.reshape(shape)


@dataclass(frozen=True)
class Kernel:
    """A PSF other than a Gaussian, for :meth:`Specimen.view`.

    ``key`` identifies it in the view cache (everything the kernel depends
    on); ``make(texel_um)`` returns it sampled on a texel grid, centred,
    odd-sized -- peak-normalised for an excitation PSF (1 where a lone
    emitter is brightest), complex for a structured-illumination envelope.
    ``extent_um`` is its half-width, for the coarse grid of wide kernels.
    """

    key: Hashable
    make: Callable[[float], np.ndarray] = field(compare=False, hash=False)
    extent_um: float = 1.0


def _blur_gaussian(density: np.ndarray, texel_um: float, origin, sigma_um: float,
                   wrap: bool) -> View:
    """Peak-normalised Gaussian over a density map (coarse grid when wide)."""
    from scipy.ndimage import gaussian_filter

    sigma_texels = sigma_um / texel_um
    factor = 1
    if sigma_texels > _COARSE_ABOVE_TEXELS:
        factor = int(sigma_texels // (_COARSE_ABOVE_TEXELS / 2))
        # A blur wider than the specimen (a focus drive tens of µm off) must
        # still leave a grid a bilinear lookup can read: 2 x 2 at the least.
        factor = max(1, min(factor, min(density.shape) // 2))
    grid = _coarsen(density, factor)
    s = sigma_texels / factor
    values = gaussian_filter(grid, s, truncate=4.0, mode='wrap' if wrap else 'constant')
    values *= np.float32(2.0 * np.pi * s * s)
    shift = 0.5 * (factor - 1) * texel_um
    return View(values=values.astype(np.float32, copy=False), texel_um=texel_um * factor,
                origin_x_um=origin[0] + shift, origin_y_um=origin[1] + shift,
                sigma_um=float(sigma_um), wrap=wrap)


def _coarsen(density: np.ndarray, factor: int) -> np.ndarray:
    if factor <= 1:
        return density
    rows = density.shape[0] // factor * factor
    cols = density.shape[1] // factor * factor
    return density[:rows, :cols].reshape(rows // factor, factor, cols // factor,
                                         factor).sum(axis=(1, 3))


def _blur_kernel(density: np.ndarray, texel_um: float, origin, kernel: Kernel,
                 wrap: bool) -> View:
    """A density map convolved with a sampled kernel (FFT)."""
    from scipy.signal import fftconvolve

    factor = 1
    # A kernel much wider than the texel is applied on a coarser grid, as a
    # wide Gaussian is: same accuracy per kernel width, far less work.
    if kernel.extent_um / texel_um > 8 * _COARSE_ABOVE_TEXELS:
        factor = int(kernel.extent_um / texel_um // (4 * _COARSE_ABOVE_TEXELS))
    grid = _coarsen(density, factor).astype(np.float32, copy=False)
    texel = texel_um * factor
    k = np.asarray(kernel.make(texel))
    if wrap:
        pad = k.shape[0] // 2
        padded = np.pad(grid, pad, mode='wrap')
        values = fftconvolve(padded, k, mode='same')[pad:-pad or None, pad:-pad or None]
    else:
        values = fftconvolve(grid, k, mode='same')
    dtype = np.complex64 if np.iscomplexobj(values) else np.float32
    shift = 0.5 * (factor - 1) * texel_um
    return View(values=values.astype(dtype, copy=False), texel_um=texel,
                origin_x_um=origin[0] + shift, origin_y_um=origin[1] + shift, wrap=wrap)


# ----------------------------------------------------------------------
# The specimen
# ----------------------------------------------------------------------

@dataclass(eq=False)
class Channel:
    """One stain of a specimen.

    ``density`` is fluorophores per texel (relative), ``fluorophore`` the
    name of its dye in :mod:`.fluorophores` (``None``: the generic dye every
    laser excites and every detector sees), ``z_um`` the height of its plane
    above the specimen's focal plane.
    """

    name: str
    density: np.ndarray
    fluorophore: Optional[str] = None
    z_um: float = 0.0


@dataclass(eq=False)
class Specimen:
    """Fluorophore maps on a common grid, in µm, and what they are.

    ``origin_um`` is the (x, y) of texel ``[0, 0]``. ``wrap`` tiles the
    specimen periodically (an image smaller than the field a camera sees).
    """

    key: Hashable
    channels: Tuple[Channel, ...]
    texel_um: float
    origin_um: Tuple[float, float]
    label_map: Optional[np.ndarray] = None
    structure_names: Tuple[str, ...] = ('none',)
    wrap: bool = False
    #: Free text: what it is and where it comes from (shown to the user).
    description: str = ''
    source: str = ''
    _total: Optional[np.ndarray] = field(default=None, repr=False)

    # -- geometry -------------------------------------------------------

    @property
    def shape(self) -> Tuple[int, int]:
        return tuple(self.channels[0].density.shape)

    @property
    def extent_um(self) -> Tuple[float, float, float, float]:
        """``(x0, x1, y0, y1)`` of the texel centres."""
        rows, cols = self.shape
        x0, y0 = self.origin_um
        return (x0, x0 + (cols - 1) * self.texel_um, y0, y0 + (rows - 1) * self.texel_um)

    @property
    def channel_names(self) -> Tuple[str, ...]:
        return tuple(channel.name for channel in self.channels)

    def channel_index(self, name) -> int:
        """Index of a channel by name or index."""
        if isinstance(name, (int, np.integer)):
            if not 0 <= int(name) < len(self.channels):
                raise IndexError(f'the specimen has {len(self.channels)} channels')
            return int(name)
        try:
            return self.channel_names.index(str(name))
        except ValueError:
            raise KeyError(f'no channel {name!r}; the specimen has '
                           f'{", ".join(self.channel_names)}') from None

    # -- data -----------------------------------------------------------

    def density(self, channel=None) -> np.ndarray:
        """Fluorophores per texel of one channel, of all together, or of a
        weighted sum (``channel`` a tuple of one weight per channel)."""
        if isinstance(channel, tuple):
            return self._weighted(channel)
        if channel is not None:
            return self.channels[self.channel_index(channel)].density
        if len(self.channels) == 1:
            return self.channels[0].density
        if self._total is None:
            total = np.zeros(self.shape, dtype=np.float32)
            for c in self.channels:
                total += c.density
            self._total = total
        return self._total

    def _weighted(self, weights: Tuple[float, ...]) -> np.ndarray:
        if len(weights) != len(self.channels):
            raise ValueError(f'one weight per channel ({len(self.channels)}), not {len(weights)}')
        cache = self.__dict__.setdefault('_weightedCache', OrderedDict())
        with _cacheLock:
            found = cache.get(weights)
        if found is None:
            found = np.zeros(self.shape, dtype=np.float32)
            for w, c in zip(weights, self.channels):
                if w:
                    found += np.float32(w) * c.density
            with _cacheLock:
                cache[weights] = found
                while len(cache) > 4:
                    cache.popitem(last=False)
        return found

    def axial_weights(self, z_um: float, fwhm_um: float) -> Optional[Tuple[float, ...]]:
        """Weights of the channels' planes for a focus at ``z_um`` with an
        axial response of this FWHM (Gaussian); None for a single plane.
        Rounded, so nearby foci share a view."""
        if len(self.channels) == 1 or not fwhm_um:
            return None
        sigma = fwhm_um / FWHM_PER_SIGMA
        return tuple(round(math.exp(-0.5 * ((c.z_um - z_um) / sigma) ** 2), 2)
                     for c in self.channels)

    def labels(self) -> Tuple[np.ndarray, Tuple[str, ...]]:
        """The structure dominating each texel (uint8) and the structure names.

        Label 0 (``"none"``) is no structure: only background.
        """
        if self.label_map is None:
            stack = np.stack([c.density for c in self.channels])
            labels = (np.argmax(stack, axis=0) + 1).astype(np.uint8)
            labels[stack.max(axis=0) <= 1e-6 * max(float(stack.max()), 1e-30)] = 0
            self.label_map = labels
            self.structure_names = ('none',) + self.channel_names
        return self.label_map, self.structure_names

    # -- views ----------------------------------------------------------

    def view(self, psf, channel=None) -> View:
        """The specimen (one channel, or all) under an excitation PSF.

        ``psf`` is a Gaussian sigma in µm (views within 2 % share), or a
        :class:`Kernel`. Cached for the process within a memory budget.
        """
        if isinstance(channel, tuple):
            index = ('weights',) + tuple(float(w) for w in channel)
        else:
            index = None if channel is None or len(self.channels) == 1 else \
                self.channel_index(channel)
        if isinstance(psf, Kernel):
            key = (self.key, index, 'kernel', psf.key)
            sigma = None
        else:
            quantum = round(math.log(max(float(psf), 1e-3) / PSF_SIGMA_UM)
                            / math.log(SIGMA_QUANTUM))
            key = (self.key, index, quantum)
            sigma = PSF_SIGMA_UM * SIGMA_QUANTUM ** quantum
        with _cacheLock:
            view = _views.get(key)
            if view is not None:
                _views.move_to_end(key)
                return view
        density = self.density(channel if isinstance(channel, tuple) else index)
        if sigma is None:
            view = _blur_kernel(density, self.texel_um, self.origin_um, psf, self.wrap)
        else:
            view = _blur_gaussian(density, self.texel_um, self.origin_um, sigma, self.wrap)
        with _cacheLock:
            _views[key] = view
            _views.move_to_end(key)
            total = sum(v.values.nbytes for v in _views.values())
            while total > VIEW_CACHE_BYTES and len(_views) > 1:
                _, dropped = _views.popitem(last=False)
                total -= dropped.values.nbytes
        return view

    def texture(self) -> np.ndarray:
        """The specimen under the default PSF, background included, on its grid."""
        view = self.view(PSF_SIGMA_UM)
        if view.texture is None:
            view.texture = (view.values + np.float32(BACKGROUND)).astype(np.float32)
        return view.texture

    def brightness(self, x_um, y_um, sigma_um: float = PSF_SIGMA_UM,
                   channel=None) -> np.ndarray:
        """Relative brightness (background to about 1) at these positions."""
        return BACKGROUND + self.view(sigma_um, channel).sample(x_um, y_um)

    # -- construction ---------------------------------------------------

    @classmethod
    def from_arrays(cls, densities, texel_um: float, *, names: Sequence[str] = (),
                    fluorophores: Sequence[Optional[str]] = (),
                    z_um: Sequence[float] = (), brightness: Sequence[float] = (),
                    center_um=(0.0, 0.0), wrap: bool = False, key: Hashable = None,
                    description: str = '', source: str = '',
                    normalise: bool = True) -> 'Specimen':
        """A specimen from 2-D arrays (one per channel, same shape).

        Values are relative fluorophore densities; each channel is scaled to
        peak at its ``brightness`` (default 1) under the default PSF, unless
        ``normalise`` is False (the arrays are taken as scaled).
        ``center_um`` is where the array's centre lies.
        """
        if isinstance(densities, np.ndarray) and densities.ndim == 2:
            densities = [densities]
        arrays = [np.clip(np.asarray(d, dtype=np.float32), 0.0, None) for d in densities]
        if not arrays or any(a.ndim != 2 for a in arrays):
            raise ValueError('a specimen is one or more 2-D arrays')
        if any(a.shape != arrays[0].shape for a in arrays):
            raise ValueError('the channels of a specimen must have one shape')
        texel_um = float(texel_um)
        if not texel_um > 0:
            raise ValueError('the pixel size of a specimen must be positive')
        rows, cols = arrays[0].shape
        origin = (float(center_um[0]) - 0.5 * (cols - 1) * texel_um,
                  float(center_um[1]) - 0.5 * (rows - 1) * texel_um)
        channels = []
        for k, array in enumerate(arrays):
            if normalise:
                peak = _default_peak(array, texel_um, wrap)
                scale = (float(brightness[k]) if k < len(brightness) else 1.0)
                if peak > 0:
                    array = array * np.float32(scale / peak)
            channels.append(Channel(
                name=str(names[k]) if k < len(names) else f'channel {k}',
                density=array.astype(np.float32, copy=False),
                fluorophore=fluorophores[k] if k < len(fluorophores) else None,
                z_um=float(z_um[k]) if k < len(z_um) else 0.0,
            ))
        if key is None:
            key = ('arrays', id(arrays[0]), texel_um)
        return cls(key=key, channels=tuple(channels), texel_um=texel_um, origin_um=origin,
                   wrap=bool(wrap), description=description, source=source)


def _default_peak(density: np.ndarray, texel_um: float, wrap: bool = False) -> float:
    """The peak of a density map under the default PSF (peak-normalised)."""
    from scipy.ndimage import gaussian_filter

    s = PSF_SIGMA_UM / texel_um
    blurred = gaussian_filter(density, s, truncate=4.0, mode='wrap' if wrap else 'constant')
    return float(blurred.max() * (2 * np.pi * s * s))


def preset_specimen(preset: str, seed: int = 0) -> Specimen:
    """A procedural preset (:data:`PRESETS`), built once per process."""
    if preset not in PRESETS:
        raise ValueError(f'preset is one of {", ".join(PRESETS)}, not {preset!r}')
    key = ('preset', int(seed), preset)
    with _cacheLock:
        specimen = _specimens.get(key)
    if specimen is not None:
        return specimen
    density, labels, names = _presets.draw(int(seed), preset)
    # Scale so the default view peaks at 1 - BACKGROUND (texture() peaks at 1).
    peak = _default_peak(density, TEXEL_UM)
    if peak > 0:
        density *= np.float32((1.0 - BACKGROUND) / peak)
    specimen = Specimen(
        key=key, channels=(Channel(name=preset, density=density),), texel_um=TEXEL_UM,
        origin_um=(-FIELD_HALF_UM, -FIELD_HALF_UM), label_map=labels,
        structure_names=names, description=f'The procedural "{preset}" preset (seed {seed}).',
    )
    with _cacheLock:
        specimen = _specimens.setdefault(key, specimen)
    return specimen


def cached_specimen(key: Hashable, build: Callable[[], Specimen]) -> Specimen:
    """The specimen under ``key``, built by ``build`` the first time."""
    with _cacheLock:
        specimen = _specimens.get(key)
    if specimen is None:
        built = build()
        with _cacheLock:
            specimen = _specimens.setdefault(key, built)
    return specimen


def clear_caches() -> None:
    """Forget every built specimen and view (tests; a changed image file)."""
    with _cacheLock:
        _specimens.clear()
        _views.clear()


__all__ = ['BACKGROUND', 'Channel', 'FIELD_HALF_UM', 'FWHM_PER_SIGMA', 'Kernel', 'PRESETS',
           'PSF_SIGMA_UM', 'SIGMA_QUANTUM', 'Specimen', 'TEXEL_UM', 'View', 'cached_specimen',
           'clear_caches', 'preset_specimen']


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
