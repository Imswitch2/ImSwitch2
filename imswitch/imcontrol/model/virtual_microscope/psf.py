"""Point spread functions: what a focus or a detection path looks like.

* :func:`focus_profiles` -- the excitation focus (circular polarisation) and
  the STED donut (a 0-2pi vortex) of an objective, as radial intensity
  profiles from the Richards-Wolf / Debye integrals. The focus is exact for
  an aplanatic lens in the scalar-plus-polarisation approximation; the donut
  is the scalar vortex focus, a stand-in for the vectorial one pySTED
  computes (Bilodeau et al. 2024; Xie et al., "Analytical description of
  high-aperture STED resolution with 0-2pi vortex phase modulation", JOSA A
  30, 1640 (2013), doi:10.1364/josaa.30.001640).
* :func:`widefield_sigma` / :func:`confocal_sigma` -- Gaussian widths of the
  same, after Zhang, Zerubia and Olivo-Marin, Appl. Opt. 46, 1819 (2007).
* :func:`detection_sigma` -- the emission PSF behind a pinhole as one
  Gaussian (its variance plus the pinhole disc's).
* :func:`geometric_defocus` -- the blur of a high-NA objective out of focus
  (a cone of light), for widefield and light-sheet detection, where
  defocus spreads light rather than losing it.
* :func:`radial_kernel` -- a radial profile sampled on a texel grid, for
  :class:`.specimen.Kernel`.

Lengths in µm.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Callable, Tuple

import numpy as np

#: Width of one Airy unit over lambda / NA (the first zero's diameter is 1.22).
AIRY_UNIT = 1.22


def _theta_grid(na: float, n: float, samples: int = 400):
    alpha = math.asin(min(na / n, 0.9999))
    theta = np.linspace(0.0, alpha, samples)
    return theta, theta[1] - theta[0]


@lru_cache(maxsize=32)
def focus_profiles(wavelength_um: float, na: float, n: float, extent_um: float = 1.5,
                   step_um: float = 0.002) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Radii and the radial intensity of the focus and of the vortex donut.

    Both are normalised to unit power: the integral of I 2 pi r dr is 1 (per
    µm^2). Returns ``(r, focus, donut)``.
    """
    from scipy.special import jv

    r = np.arange(0.0, extent_um + step_um, step_um)
    theta, dtheta = _theta_grid(na, n)
    k = 2.0 * np.pi * n / wavelength_um
    st, ct = np.sin(theta), np.cos(theta)
    apod = np.sqrt(ct) * st
    arg = k * np.outer(r, st)
    # Richards-Wolf integrals; circular polarisation adds the cross terms
    # in quadrature: I = |I0|^2 + 2 |I1|^2 + |I2|^2.
    i0 = (apod * (1 + ct) * jv(0, arg)).sum(axis=1) * dtheta
    i1 = (apod * st * jv(1, arg)).sum(axis=1) * dtheta
    i2 = (apod * (1 - ct) * jv(2, arg)).sum(axis=1) * dtheta
    focus = i0 ** 2 + 2 * i1 ** 2 + i2 ** 2
    # The vortex shifts the angular order by one: J1 in the main term.
    e1 = (apod * (1 + ct) * jv(1, arg)).sum(axis=1) * dtheta
    donut = e1 ** 2
    for profile in (focus, donut):
        power = float(np.trapezoid(profile * 2 * np.pi * r, r))
        profile /= power
    return r, focus, donut


def fwhm(r: np.ndarray, profile: np.ndarray) -> float:
    """Full width at half maximum of a radial profile peaked at r = 0."""
    half = profile[0] / 2.0
    below = np.flatnonzero(profile < half)
    if below.size == 0:
        return float('inf')
    i = int(below[0])
    r0, r1, p0, p1 = r[i - 1], r[i], profile[i - 1], profile[i]
    return float(2 * (r0 + (half - p0) * (r1 - r0) / (p1 - p0)))


def widefield_sigma(wavelength_um: float, na: float, n: float = 1.518) -> float:
    """Lateral Gaussian sigma of a widefield PSF (Zhang et al. 2007,
    non-paraxial for NA >= 0.7, paraxial below)."""
    k = 2 * math.pi / wavelength_um
    if na < 0.7:
        return math.sqrt(2.0) / (k * na)
    c = math.cos(math.asin(min(na / n, 0.9999)))
    inner = (4 - 7 * c ** 1.5 + 3 * c ** 3.5) / (7 * (1 - c ** 1.5))
    return 1.0 / (n * k * math.sqrt(inner))


def confocal_sigma(excitation_um: float, emission_um: float, na: float) -> float:
    """Lateral Gaussian sigma of a confocal PSF with a small pinhole
    (Zhang et al. 2007, paraxial)."""
    kx, km = 2 * math.pi / excitation_um, 2 * math.pi / emission_um
    return math.sqrt(2.0) / (na * math.sqrt(kx * kx + km * km))


def detection_sigma(emission_um: float, na: float, pinhole_au: float) -> float:
    """The emission PSF (FWHM lambda / 2 NA) seen through a pinhole of
    ``pinhole_au`` Airy units, as one Gaussian: the disc adds its variance."""
    sigma = emission_um / (2 * na) / (2 * math.sqrt(2 * math.log(2)))
    radius = 0.5 * pinhole_au * AIRY_UNIT * emission_um / na
    return math.sqrt(sigma * sigma + radius * radius / 4.0)


def geometric_defocus(sigma0_um: float, z_um, na: float, n: float = 1.518):
    """Sigma of a defocused high-NA PSF: the in-focus width plus the cone's
    disc (radius z tan(alpha), sigma half that) in quadrature. The light is
    spread, not lost."""
    tan = na / math.sqrt(max(n * n - na * na, 1e-6))
    z = np.asarray(z_um, dtype=float)
    return np.sqrt(sigma0_um ** 2 + (0.5 * z * tan) ** 2)


def radial_kernel(profile: Callable[[np.ndarray], np.ndarray], texel_um: float,
                  extent_um: float) -> np.ndarray:
    """A radial profile sampled at the texel centres of an odd square grid
    reaching ``extent_um`` from the centre."""
    half = max(1, int(math.ceil(extent_um / texel_um)))
    d = np.arange(-half, half + 1) * texel_um
    radius = np.hypot(d[:, None], d[None, :])
    return np.asarray(profile(radius), dtype=np.float64)


def diffraction_extent_um(coeffs_nm, wavelength_um: float, na: float) -> float:
    """Half-width that holds an aberrated diffraction PSF: three Airy radii,
    plus four for each wave RMS of aberration (the light it scatters)."""
    rms_waves = math.sqrt(sum(float(c) ** 2 for _, c in coeffs_nm)) / (wavelength_um * 1e3)
    return (3.0 + 4.0 * rms_waves) * wavelength_um / na


def aberrated_kernel(coeffs_nm, wavelength_um: float, na: float, texel_um: float,
                     sigma_um: float, extra_sigma_um: float = 0.0,
                     extent_um: float = 0.0) -> np.ndarray:
    """A widefield detection PSF with a pupil aberration, for :class:`.specimen.Kernel`.

    Scalar Fourier optics: a uniform pupil of radius NA / lambda carrying the
    phase ``2 pi / lambda * sum(c_j Z_j)`` (``coeffs_nm``: ``(noll, nm RMS)``
    pairs, the Noll-normalised basis), its intensity point spread function,
    then a Gaussian of ``extra_sigma_um`` (what the camera adds to the
    diffraction PSF: a wider configured PSF, the pixel, defocus). Scaled to
    the flux of a peak-normalised Gaussian of ``sigma_um`` (what the camera's
    Gaussian path gives), so an aberration spreads the light and lowers the
    peak without losing photons. An approximation at high NA, as every scalar
    model is; what it is for is the change with the aberration.

    The pupil transform spans only the diffraction PSF
    (:func:`diffraction_extent_um`), on sub-texels fine enough for its
    highest frequency (2 NA / lambda), whatever the texel: a wide defocus
    blur on a coarse grid costs a small transform and a Gaussian, not a
    transform as wide as the blur.
    """
    from scipy.ndimage import gaussian_filter

    from imswitch.imcommon.model.zernike import zernike

    wavelength_nm = wavelength_um * 1e3
    extent = max(extent_um, 6.0 * sigma_um, 3.0 * wavelength_um / na)
    half = max(2, int(math.ceil(extent / texel_um)))
    kmax = na / wavelength_um
    # The diffraction part, on an odd number of sub-texels per texel.
    half_d = min(half, max(2, int(math.ceil(diffraction_extent_um(coeffs_nm, wavelength_um, na)
                                            / texel_um))))
    sub = max(1, int(math.ceil(texel_um * 4.0 * kmax)))
    sub += 1 - sub % 2
    fine = texel_um / sub
    side = (2 * half_d + 1) * sub
    size = 2 * side
    f = np.fft.fftfreq(size, d=fine)
    fy, fx = np.meshgrid(f, f, indexing='ij')
    rho = np.hypot(fx, fy) / kmax
    inside = rho <= 1.0
    theta = np.arctan2(fy, fx)
    phase = np.zeros(rho.shape)
    for j, c in coeffs_nm:
        if c:
            phase += (2.0 * math.pi * float(c) / wavelength_nm) * np.where(
                inside, zernike(int(j), np.where(inside, rho, 0.0), theta), 0.0)
    pupil = inside * np.exp(1j * phase)
    intensity = np.abs(np.fft.fftshift(np.fft.ifft2(pupil))) ** 2
    total = intensity.sum()
    c0 = size // 2 - side // 2
    core = intensity[c0:c0 + side, c0:c0 + side]
    if sub > 1:
        n_d = 2 * half_d + 1
        core = core.reshape(n_d, sub, n_d, sub).sum(axis=(1, 3))
    kernel = np.zeros((2 * half + 1, 2 * half + 1))
    o = half - half_d
    kernel[o:o + 2 * half_d + 1, o:o + 2 * half_d + 1] = core
    if extra_sigma_um > 0:
        kernel = gaussian_filter(kernel, extra_sigma_um / texel_um, mode='constant')
    return kernel * (2.0 * math.pi * (sigma_um / texel_um) ** 2 / total)

__all__ = ['AIRY_UNIT', 'aberrated_kernel', 'confocal_sigma', 'diffraction_extent_um', 'detection_sigma', 'focus_profiles', 'fwhm',
           'geometric_defocus', 'radial_kernel', 'widefield_sigma']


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
