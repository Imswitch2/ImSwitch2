"""STED: pulsed stimulated-emission depletion with a vortex donut.

The physics is pySTED's (Bilodeau et al., "Development of AI-assisted
microscopy frameworks through realistic simulation with pySTED", Nat. Mach.
Intell. 6, 1197 (2024), doi:10.1038/s42256-024-00903-w), reimplemented here
from its equations, on the model of Leutenegger, Eggeling and Hell, Opt.
Express 18, 26417 (2010), with time gating, and the bleaching of Oracz et
al., Sci. Rep. 7, 11354 (2017):

* the excitation (average power ``P_ex`` at the sample) excites a molecule
  per pulse with probability ``p_exc = 1 - exp(-sigma_abs phi_ex T)``,
  ``phi_ex = I_ex lambda_ex / (h c)``, ``T`` the pulse period -- it
  saturates, and the focus flattens;
* the donut (peak intensity ``I_sted = P_sted / (f_rep tau_sted)`` times its
  normalised profile, plus a ``zeroResidual`` of its maximum at the centre)
  depletes with saturation factor ``zeta = I_sted / I_s``,
  ``I_s = h c / (tau_fl lambda_sted sigma_ste)``; the share of excitations
  that fluoresce inside the detection gate ``[t_d, t_d + w]`` is pySTED's
  eta(zeta, gamma) with ``gamma = zeta k_vib / (zeta k_fl + k_vib)``;
* STED light excites a little itself (anti-Stokes):
  ``sigma_abs(lambda_sted) I_sted lambda_sted / (hc) tau_sted q``;
* the pinhole sees the emission PSF (FWHM lambda_em / 2NA) through a disc
  of ``pinholeAu`` Airy units;
* effective PSF: ``(p_exc eta + p_as) h_det``, relative to the confocal
  readout at full excitation power, so a lone emitter in the centre of the
  focus reads 1 at full excitation and no STED light (as in confocal mode);
* bleaching: a molecule in the excited state bleaches under STED light at
  ``k = k0 I + k1 I^b``; per pulse ``B = k S1_0 (1 - exp(-k_fl tau_sted
  (1 + gamma))) / (k_fl (1 + gamma))``, plus ``bleach_per_excitation`` of
  every excitation (pySTED leaves this out, so its confocal never bleaches).

The profiles of the focus and the donut are the Debye integrals of
:mod:`.psf`; for speed the effective PSF of a setting is computed once,
sampled on the specimen's texels and applied by FFT (:class:`.Kernel`), and
the bleaching is accumulated on a grid as dwell time convolved with the
bleach-rate profile -- the same as pySTED's pixel loop, at about a thousand
times its speed (pySTED's binomial thinning of integer molecules is replaced
by the expected survival).
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from typing import Mapping, Optional, Tuple

import numpy as np

from . import fluorophores as dyes
from .illumination import Laser, parse_lasers
from .psf import detection_sigma, focus_profiles, radial_kernel
from .specimen import Kernel

#: Planck constant (J s) and speed of light (m/s).
_H = 6.62607015e-34
_C = 299792458.0
#: Effective PSFs of settings within this factor of power share a kernel.
POWER_QUANTUM = 1.03
#: Kernels reach this far from the beam, µm.
_KERNEL_EXTENT_UM = 0.9


@dataclass(frozen=True)
class StedOptics:
    """The STED part of a ``mockSample`` block (``"modality": "sted"``).

    Powers are at the sample, for a laser of efficiency 1 at the top of its
    range: ``excitationPowerUw`` (default 20 µW) and ``depletionPowerMw``
    (350 mW, the top of pySTED's range; about 60 nm with ATTO 647N at
    775 nm). Wavelengths default to the lasers' own (else 640 nm and
    775 nm); the emission to the dye's peak. ``fluorophore`` is the dye of a
    specimen channel that names none (default ``ATTO647N``, pySTED's fitted
    dye).
    """

    depletion: Tuple[Laser, ...] = ()
    na: float = 1.4
    n: float = 1.518
    excitation_nm: Optional[float] = None
    depletion_nm: Optional[float] = None
    emission_nm: Optional[float] = None
    excitation_power_uw: float = 20.0
    depletion_power_mw: float = 350.0
    pulse_ps: float = 400.0
    repetition_mhz: float = 40.0
    zero_residual: float = 0.01
    gate_delay_ns: float = 0.75
    gate_width_ns: float = 8.0
    pinhole_au: float = 0.7
    fluorophore: str = 'ATTO647N'
    anti_stokes: bool = True
    bleaching: bool = True
    _cache: dict = field(default_factory=dict, compare=False, repr=False, hash=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, compare=False, repr=False,
                                  hash=False)

    @classmethod
    def from_property(cls, value: Mapping) -> 'StedOptics':
        keys = {'na': 'na', 'refractiveIndex': 'n', 'excitationNm': 'excitation_nm',
                'depletionNm': 'depletion_nm', 'emissionNm': 'emission_nm',
                'excitationPowerUw': 'excitation_power_uw',
                'depletionPowerMw': 'depletion_power_mw', 'stedPulsePs': 'pulse_ps',
                'repetitionRateMHz': 'repetition_mhz', 'zeroResidual': 'zero_residual',
                'gateDelayNs': 'gate_delay_ns', 'gateWidthNs': 'gate_width_ns',
                'pinholeAu': 'pinhole_au'}
        kw = {attr: float(value[key]) for key, attr in keys.items() if value.get(key) is not None}
        if value.get('fluorophore') is not None:
            kw['fluorophore'] = str(value['fluorophore'])
        if value.get('antiStokes') is not None:
            kw['anti_stokes'] = bool(value['antiStokes'])
        if value.get('stedBleaching') is not None:
            kw['bleaching'] = bool(value['stedBleaching'])
        optics = cls(depletion=parse_lasers(value.get('depletion'), 'depletion'), **kw)
        if not optics.depletion:
            raise ValueError('mockSample "modality": "sted" needs "depletion": the STED lasers')
        dye = dyes.get(optics.fluorophore)
        if dye.sigma_ste_m2 is None:
            raise ValueError(f'mockSample "fluorophore" {dye.name} has no STED cross-section; '
                             f'use one that has (ATTO647N, EGFP)')
        if not 0 < optics.na < optics.n:
            raise ValueError('mockSample "na" must be positive and below "refractiveIndex"')
        for attr in ('excitation_power_uw', 'depletion_power_mw', 'pulse_ps',
                     'repetition_mhz', 'gate_width_ns', 'pinhole_au'):
            if getattr(optics, attr) <= 0:
                raise ValueError('mockSample STED powers, pulse, rate, gate width and pinhole '
                                 'must be positive')
        if not 0 <= optics.zero_residual < 1 or optics.gate_delay_ns < 0:
            raise ValueError('mockSample "zeroResidual" is 0 to 1 and "gateDelayNs" not negative')
        period_ns = 1e3 / optics.repetition_mhz
        if optics.gate_delay_ns + optics.gate_width_ns > period_ns:
            # The gate model sums earlier pulses' decays inside one period.
            raise ValueError(f'mockSample "gateDelayNs" + "gateWidthNs" must fit in the pulse '
                             f'period ({period_ns:g} ns at {optics.repetition_mhz:g} MHz)')
        return optics

    # ------------------------------------------------------------------

    def dye(self, name: Optional[str]) -> dyes.Fluorophore:
        """The dye of a channel; a channel without STED constants takes the
        block's ``fluorophore``."""
        dye = dyes.get(name)
        if dye.sigma_ste_m2 is None:
            return dyes.get(self.fluorophore)
        return dye

    def wavelengths(self, dye: dyes.Fluorophore, excitation_nm=None, depletion_nm=None):
        """(excitation, depletion, emission) wavelengths, nm."""
        ex = self.excitation_nm or excitation_nm or (dye.excitation_nm and dye.excitation_nm - 5)
        sted = self.depletion_nm or depletion_nm or 775.0
        em = self.emission_nm or dye.emission_nm or 680.0
        return float(ex or 640.0), float(sted), float(em)

    @staticmethod
    def quantise(fraction: float) -> int:
        """Power fraction -> kernel index (0: off)."""
        if fraction <= 1e-6:
            return -10 ** 6
        return int(round(math.log(fraction) / math.log(POWER_QUANTUM)))

    @staticmethod
    def level(index: int) -> float:
        return 0.0 if index <= -10 ** 6 else POWER_QUANTUM ** index

    # ------------------------------------------------------------------
    # The physics, radially
    # ------------------------------------------------------------------

    def _profiles(self, dye, wavelengths):
        ex, sted, em = wavelengths
        r, focus, _ = focus_profiles(round(ex * 1e-3, 4), self.na, self.n, _KERNEL_EXTENT_UM)
        r2, _, donut = focus_profiles(round(sted * 1e-3, 4), self.na, self.n, _KERNEL_EXTENT_UM)
        donut = np.interp(r, r2, donut)
        peak = donut.max()
        # A residual at the zero, the maximum kept (pySTED's zero_residual).
        donut = (donut + self.zero_residual * peak) / (1.0 + self.zero_residual)
        s = detection_sigma(em * 1e-3, self.na, self.pinhole_au)
        h_det = np.exp(-0.5 * (r / s) ** 2)
        return r, focus * 1e12, donut * 1e12, h_det        # intensities per m^2

    def _rates(self, dye, wavelengths, p_ex: float, p_sted: float):
        """Per-pulse excitation, gated fluorescence share and bleach rate
        (1/s) at each radius, for power fractions ``p_ex`` and ``p_sted``."""
        ex, sted, em = wavelengths
        r, focus, donut, h_det = self._profiles(dye, wavelengths)
        period = 1e-6 / self.repetition_mhz
        tau = dye.lifetime_ns * 1e-9
        k_fl = 1.0 / tau
        k_vib = 1.0 / (dye.vibrational_ps * 1e-12)
        tau_sted = self.pulse_ps * 1e-12
        # Excitation: photons per m^2 per pulse at each radius.
        i_ex = p_ex * self.excitation_power_uw * 1e-6 * focus
        photons = i_ex * ex * 1e-9 / (_H * _C) * period
        # The power fraction already carries the dye's absorption at each
        # laser's wavelength (the stain's light): the peak cross-section here.
        s1 = 1.0 - np.exp(-dye.absorption_m2 * photons)
        # Depletion.
        i_sted = p_sted * self.depletion_power_mw * 1e-3 * donut / (self.repetition_mhz * 1e6
                                                                    * tau_sted)
        sigma_ste = dye.sted_cross_section(sted) or 0.0
        if sigma_ste > 0:
            i_sat = _H * _C / (tau * sted * 1e-9 * sigma_ste)
            zeta = i_sted / i_sat
        else:
            zeta = np.zeros_like(i_sted)
        gamma = zeta * k_vib / (zeta * k_fl + k_vib)
        eta = gated_fraction(gamma, k_fl, tau_sted, self.gate_delay_ns * 1e-9,
                             self.gate_width_ns * 1e-9, period)
        signal = s1 * dye.quantum_yield * eta
        if self.anti_stokes and p_sted > 0:
            sigma_as = dye.absorption_at(sted)
            signal = signal + sigma_as * i_sted * sted * 1e-9 / (_H * _C) * tau_sted \
                * dye.quantum_yield * eta
        signal = signal * h_det
        # Bleaching (Oracz et al. 2017; pySTED's get_k_bleach), per second.
        k = dye.bleach_k0 * i_sted + dye.bleach_k1 * np.power(i_sted, dye.bleach_b)
        per_pulse = k * s1 * (1.0 - np.exp(-k_fl * tau_sted * (1.0 + gamma))) \
            / (k_fl * (1.0 + gamma))
        bleach = (per_pulse + dye.bleach_per_excitation * s1) * self.repetition_mhz * 1e6
        return r, signal, bleach, eta

    def _reference(self, dye, wavelengths) -> float:
        """The confocal readout at full excitation, at the centre."""
        key = ('ref', dye.name, wavelengths)
        with self._lock:
            ref = self._cache.get(key)
        if ref is None:
            _, signal, _, _ = self._rates(dye, wavelengths, 1.0, 0.0)
            ref = float(signal[0]) or 1.0
            with self._lock:
                self._cache[key] = ref
        return ref

    def profile(self, dye, wavelengths, p_ex: float, p_sted: float):
        """Radii and the relative effective PSF (1: a lone emitter in the
        centre of the confocal focus at full excitation)."""
        r, signal, _, _ = self._rates(dye, wavelengths, p_ex, p_sted)
        return r, signal / self._reference(dye, wavelengths)

    def relative_area(self, dye, wavelengths, ex_index: int, sted_index: int) -> float:
        """The effective PSF's volume over the default confocal PSF's (a
        Gaussian of sigma 0.1 µm, peak 1): what a uniform layer of
        fluorophores -- autofluorescence -- gives under this setting."""
        key = ('area', dye.name, wavelengths, ex_index, sted_index)
        with self._lock:
            area = self._cache.get(key)
        if area is None:
            from .specimen import PSF_SIGMA_UM
            r, rel = self.profile(dye, wavelengths, self.level(ex_index), self.level(sted_index))
            area = float(np.trapezoid(rel * 2 * np.pi * r, r) / (2 * np.pi * PSF_SIGMA_UM ** 2))
            with self._lock:
                self._cache[key] = area
        return area

    def kernel(self, dye, wavelengths, ex_index: int, sted_index: int) -> Kernel:
        """The effective PSF of a quantised setting, as a view kernel."""
        p_ex, p_sted = self.level(ex_index), self.level(sted_index)
        key = ('sted', dye.name, wavelengths, self.na, self.n, self.pinhole_au,
               self.zero_residual, self.gate_delay_ns, self.gate_width_ns, self.pulse_ps,
               self.repetition_mhz, self.excitation_power_uw, self.depletion_power_mw,
               self.anti_stokes, ex_index, sted_index)

        def make(texel_um):
            r, rel = self.profile(dye, wavelengths, p_ex, p_sted)
            return radial_kernel(lambda radius: np.interp(radius, r, rel, right=0.0),
                                 texel_um, _KERNEL_EXTENT_UM)

        return Kernel(key=key, make=make, extent_um=_KERNEL_EXTENT_UM)

    def bleach_kernel(self, dye, wavelengths, ex_index: int, sted_index: int,
                      cell_um: float) -> np.ndarray:
        """Bleach rate (1/s) of a molecule at each grid offset from the beam."""
        key = ('bleach', dye.name, wavelengths, ex_index, sted_index, cell_um)
        with self._lock:
            kernel = self._cache.get(key)
        if kernel is None:
            r, _, bleach, _ = self._rates(dye, wavelengths, self.level(ex_index),
                                          self.level(sted_index))
            kernel = radial_kernel(lambda radius: np.interp(radius, r, bleach, right=0.0),
                                   cell_um, _KERNEL_EXTENT_UM)
            with self._lock:
                self._cache[key] = kernel
        return kernel

    def resolution_nm(self, dye_name=None, p_ex: float = 1.0, p_sted: float = 1.0,
                      excitation_nm=None, depletion_nm=None) -> float:
        """FWHM of the effective PSF at these power fractions, nm."""
        from .psf import fwhm
        dye = self.dye(dye_name)
        r, rel = self.profile(dye, self.wavelengths(dye, excitation_nm, depletion_nm),
                              p_ex, p_sted)
        return 1e3 * fwhm(r, rel)


def gated_fraction(gamma, k_fl: float, tau_sted: float, delay: float, width: float,
                   period: float):
    """Share of excitations that fluoresce inside the gate (pySTED's eta).

    An instantaneous excitation at t = 0, a rectangular STED pulse from 0 to
    ``tau_sted`` adding ``gamma k_fl`` to the decay, detection from
    ``delay`` to ``delay + width``, summed over earlier pulses of
    ``period``.
    """
    gamma = np.asarray(gamma, dtype=float)
    end = delay + width
    norm = 1.0 - math.exp(-k_fl * period)
    if delay < tau_sted:
        inside = (np.exp(-k_fl * delay * (1 + gamma))
                  + gamma * np.exp(-k_fl * tau_sted * (1 + gamma))) / (1 + gamma)
        return (inside - np.exp(-k_fl * (gamma * tau_sted + end))) / norm
    return np.exp(-k_fl * gamma * tau_sted) * (math.exp(-k_fl * delay)
                                                - math.exp(-k_fl * end)) / norm


class StedBleaching:
    """Bleaching of the specimen by a STED scan, per channel, on a grid.

    Each detector sample adds its dwell time at the beam position; once per
    block of samples the dwell is convolved with the bleach-rate profile of
    the setting (``StedOptics.bleach_kernel``) into an exposure in e-folds:
    the fraction of molecules left is ``exp(-exposure)``. So the donut
    bleaches the lines it passes before they are read, and the next frame
    sees what this one left.
    """

    def __init__(self, extent_um, cell_um: float = 0.04, channels: int = 1):
        x0, x1, y0, y1 = extent_um
        margin = _KERNEL_EXTENT_UM + cell_um
        self.cell_um = float(cell_um)
        self.origin = (x0 - margin, y0 - margin)
        self.shape = (int(math.ceil((y1 - y0 + 2 * margin) / cell_um)) + 1,
                      int(math.ceil((x1 - x0 + 2 * margin) / cell_um)) + 1)
        self._dose = [np.zeros(self.shape, dtype=np.float32) for _ in range(channels)]
        self._lock = threading.Lock()

    def _cells(self, x_um, y_um):
        c = np.rint((np.asarray(x_um, float) - self.origin[0]) / self.cell_um).astype(np.intp)
        r = np.rint((np.asarray(y_um, float) - self.origin[1]) / self.cell_um).astype(np.intp)
        inside = (c >= 0) & (c < self.shape[1]) & (r >= 0) & (r < self.shape[0])
        return r, c, inside

    def survival(self, channel: int, x_um, y_um) -> np.ndarray:
        """Fraction of the channel's molecules left at these positions."""
        r, c, inside = self._cells(x_um, y_um)
        dose = np.zeros(r.shape, dtype=np.float32)
        with self._lock:
            dose[inside] = self._dose[channel][r[inside], c[inside]]
        return np.exp(-dose)

    def expose(self, channel: int, x_um, y_um, seconds, kernel: np.ndarray) -> None:
        """Dwell ``seconds`` at these beam positions under a bleach-rate kernel."""
        from scipy.signal import fftconvolve

        r, c, inside = self._cells(x_um, y_um)
        if not inside.any():
            return
        seconds = np.broadcast_to(np.asarray(seconds, float), r.shape)[inside]
        r, c = r[inside], c[inside]
        half = kernel.shape[0] // 2
        r0, r1 = max(int(r.min()) - half, 0), min(int(r.max()) + half + 1, self.shape[0])
        c0, c1 = max(int(c.min()) - half, 0), min(int(c.max()) + half + 1, self.shape[1])
        dwell = np.zeros((r1 - r0, c1 - c0))
        np.add.at(dwell, (r - r0, c - c0), seconds)
        added = fftconvolve(dwell, kernel, mode='same')
        with self._lock:
            self._dose[channel][r0:r1, c0:c1] += np.maximum(added, 0.0).astype(np.float32)

    def exposure_map(self, channel: int = 0) -> np.ndarray:
        """The accumulated exposure, e-folds (a copy)."""
        with self._lock:
            return self._dose[channel].copy()


__all__ = ['POWER_QUANTUM', 'StedBleaching', 'StedOptics', 'gated_fraction']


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
