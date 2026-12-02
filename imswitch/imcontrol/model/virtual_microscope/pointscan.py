"""Point scanning: what an APD or PMT reads of the specimen during a scan.

:class:`PointScanOptics` is the point-scan side of a ``mockSample`` block;
:class:`PointScanSignal` turns a scan's signals -- where its scanner
waveforms put the beam (``axes``, ``zAxis``), which lasers light the sample
and how strongly (:mod:`.illumination`) -- into the relative brightness under
the beam at every detector sample, with saturation and photobleaching
(:mod:`.photophysics`).

Two modalities (``"modality"``):

* ``confocal`` (the default) -- a Gaussian excitation PSF (``psfFwhmUm``),
  saturating as I / (I + I_sat) and widening with it, a pinhole that rejects
  defocused light;
* ``sted`` -- pulsed STED with a vortex donut (:mod:`.sted`, pySTED's
  physics): the ``depletion`` lasers' power, from the scan or as set, sets
  the effective PSF and how fast the donut bleaches.

A specimen with several stains (:mod:`.specimen`, :mod:`.images`) is seen
stain by stain: each laser excites a stain as well as its dye absorbs at the
laser's wavelength, and the detector collects the share of its emission in
``detectionBandNm`` (:mod:`.fluorophores`). The generic dye of the presets
is excited by every laser and seen by every detector, as before.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import List, Mapping, Optional, Tuple

import numpy as np

from . import fluorophores as dyes
from .illumination import (
    Laser, LaserStates, axis_um, laser_light, laser_part, laser_wavelength, parse_lasers,
)
from .photophysics import (
    RAYLEIGH_UM, Bleaching, Photophysics, defocus, parse_bleach_half_life,
)
from .sample import MockSample
from .specimen import BACKGROUND, FWHM_PER_SIGMA, PSF_SIGMA_UM

#: The point-scan modalities, by ``"modality"``.
MODALITIES = ('confocal', 'sted')
#: Scan samples handled at once when bleaching acts within a scan: the
#: samples of a block see what earlier blocks bleached. Half a raster's
#: line -- its sweep -- (a serpentine's line), within these bounds
#: (:func:`_bleach_block`): a line then sees the donut's pre-bleaching by
#: the lines before it, never in steps of whole lines; what the beam
#: bleaches ahead of itself on its own line, a few percent of what the
#: lines before did, is left out within a block. An eighth of a line did
#: not resolve it either (at 20 nm pixels a block was 1.5 µm, five donut
#: radii) and cost a millisecond a block: a STED scan with bleaching made
#: its samples slower than a 1 MHz detector takes them, and its image
#: trailed the scan (reported 2026-12-02).
_BLEACH_BLOCK = (16, 4096)


@dataclass(frozen=True)
class PointScanOptics:
    """The point-scan side of the ``mockSample`` block.

    ``psfFwhmUm`` (default 0.235), ``rayleighRangeUm`` (0.4), ``excitation``
    (lasers that excite the sample; all light when absent) with its
    :class:`Photophysics` (``saturationPower``, ``scatterBackground``),
    ``bleachHalfLifeS`` (none: no bleaching) and ``darkCountRate`` (counts
    per second, APD only; default 0). ``modality`` (``confocal`` or ``sted``,
    with its :class:`.sted.StedOptics`), ``fluorophore`` (the dye of a
    specimen that names none), ``detectionBandNm`` (``[low, high]``: the
    emission the detector collects; all when absent) and ``deadTimeNs``
    (APD dead time, default 0).
    """

    psf_sigma_um: float = PSF_SIGMA_UM
    rayleigh_um: float = RAYLEIGH_UM
    excitation: Tuple[Laser, ...] = ()
    bleach_half_life_s: Optional[float] = None
    dark_count_rate: float = 0.0
    physics: Optional[Photophysics] = None
    modality: str = 'confocal'
    sted: Optional[object] = None
    fluorophore: Optional[str] = None
    detection_band_nm: Optional[Tuple[float, float]] = None
    dead_time_s: float = 0.0

    @classmethod
    def from_property(cls, value) -> 'PointScanOptics':
        if not isinstance(value, Mapping):
            return cls()
        fwhm = value.get('psfFwhmUm')
        modality = str(value.get('modality', 'confocal')).lower()
        if modality not in MODALITIES:
            raise ValueError(f'mockSample "modality" of a point detector is one of '
                             f'{", ".join(MODALITIES)}, not {modality!r}')
        sted = None
        if modality == 'sted':
            from .sted import StedOptics
            sted = StedOptics.from_property(value)
        band = value.get('detectionBandNm')
        if band is not None:
            if len(band) != 2 or float(band[0]) >= float(band[1]):
                raise ValueError('mockSample "detectionBandNm" is [<low nm>, <high nm>]')
            band = (float(band[0]), float(band[1]))
        dye = value.get('fluorophore')
        if dye is not None:
            dyes.get(dye)                   # an unknown dye is named at start-up
        optics = cls(
            psf_sigma_um=PSF_SIGMA_UM if fwhm is None else float(fwhm) / FWHM_PER_SIGMA,
            rayleigh_um=float(value.get('rayleighRangeUm', RAYLEIGH_UM)),
            excitation=parse_lasers(value.get('excitation'), 'excitation'),
            bleach_half_life_s=parse_bleach_half_life(value),
            dark_count_rate=float(value.get('darkCountRate', 0.0)),
            physics=_physics(value, modality),
            modality=modality,
            sted=sted,
            fluorophore=None if dye is None else str(dye),
            detection_band_nm=band,
            dead_time_s=float(value.get('deadTimeNs', 0.0)) * 1e-9,
        )
        if optics.psf_sigma_um <= 0 or optics.rayleigh_um <= 0 or optics.dark_count_rate < 0:
            raise ValueError('mockSample "psfFwhmUm" and "rayleighRangeUm" must be positive '
                             'and "darkCountRate" not negative')
        if optics.dead_time_s < 0:
            raise ValueError('mockSample "deadTimeNs" must not be negative')
        return optics

    def make_bleaching(self, sample: Optional[MockSample]):
        """The bleaching state a detector keeps for its life (None: none)."""
        if self.sted is not None and self.sted.bleaching and sample is not None:
            from .sted import StedBleaching
            specimen = sample.specimen
            return StedBleaching(specimen.extent_um, channels=len(specimen.channels))
        if self.bleach_half_life_s:
            return Bleaching(self.bleach_half_life_s)
        return None


def _physics(value, modality):
    """The block's photophysics; a STED scan has no scatter background unless
    it asks for one (its autofluorescence is depleted with the rest)."""
    physics = Photophysics.from_property(value)
    if physics is not None and modality == 'sted' and value.get('scatterBackground') is None:
        physics = Photophysics(saturation=physics.saturation, scatter=0.0)
    return physics


@dataclass
class _Stain:
    """One channel of the specimen as this scan sees it."""

    view_channel: Optional[int]       # None: the whole specimen (one channel)
    index: int
    dye: dyes.Fluorophore
    weight: float                     # share of its emission the detector collects
    light: Optional[np.ndarray]       # excitation of this stain per scan sample
    z_um: float = 0.0                 # height of its plane


class PointScanSignal:
    """Relative brightness under the beam at every detector sample of one scan.

    Built from the scan's signals (and the lasers' set state, ``states``)
    when the scan is built; called with the detector samples a scan worker
    reads, in order. 1 is about the brightest structure in focus at nominal
    excitation; the background is :data:`BACKGROUND` (plus the scatter of
    :class:`Photophysics`, in proportion to the light).
    ``samples_per_scan_sample`` detector samples share one scan (waveform)
    sample.
    """

    def __init__(self, sample: MockSample, optics: PointScanOptics, signalDict,
                 samples_per_scan_sample: int, detector_rate_hz: float,
                 bleaching=None, states: Optional[LaserStates] = None):
        self.sample = sample
        self.optics = optics
        self._specimen = None
        self._per = max(1, int(samples_per_scan_sample))
        self._dt = 1.0 / float(detector_rate_hz) if detector_rate_hz else 0.0
        self._bleaching = bleaching
        self._xy = [axis_um(signalDict, axis) for axis in sample.axes]
        if len(self._xy) == 1:
            self._xy.append(None)
        lengths = [p.size for p in self._xy if p is not None]
        self._n = max(lengths) if lengths else 0
        z = axis_um(signalDict, sample.z_axis)
        self._z = None if z is None else z - sample.focus_um
        if self._z is not None:
            self._n = max(self._n, self._z.size)
        self._states = states
        self._signals = signalDict
        excitation = optics.excitation
        if optics.sted is not None:
            # STED's physics needs watts: a calibrated laser's full range is
            # its calibrated power, not the block's assumption.
            excitation = _physical(excitation, states, optics.sted.excitation_power_uw * 1e-6)
        self._excitation = excitation
        self._light = (laser_light(signalDict, excitation, self._n, states=states)
                       if self._n else None)
        self._stains: List[_Stain] = []
        self._depletion = None
        self._wavelengths = (None, None)
        if self._n:
            self._stains = self._seen_stains(signalDict, states)
            if optics.sted is not None:
                self._depletion = laser_light(
                    signalDict, _physical(optics.sted.depletion, states,
                                          optics.sted.depletion_power_mw * 1e-3),
                    self._n, states=states)
                self._wavelengths = (
                    next((w for w in (laser_wavelength(laser, states)
                                      for laser in optics.excitation) if w), None),
                    next((w for w in (laser_wavelength(laser, states)
                                      for laser in optics.sted.depletion) if w), None),
                )
        # One generic stain seen whole: the original single-map computation.
        self._simple = (optics.sted is None and len(self._stains) == 1
                        and self._stains[0].weight == 1.0 and self._stains[0].z_um == 0
                        and self._stains[0].light is self._light)
        self._block = _bleach_block(self._xy)

    def _view(self, psf, channel=None):
        """The specimen under a PSF. The specimen is looked up once per scan:
        naming it (an image file) costs a file-system lookup, once per block
        of samples otherwise."""
        if self._specimen is None:
            self._specimen = self.sample.specimen
        return self._specimen.view(psf, channel)

    def _seen_stains(self, signalDict, states) -> List[_Stain]:
        specimen = self.sample.specimen
        optics = self.optics
        parts = None
        stains = []
        single = len(specimen.channels) == 1
        for k, channel in enumerate(specimen.channels):
            dye = dyes.get(channel.fluorophore or optics.fluorophore)
            if optics.sted is not None and dye.sigma_ste_m2 is None:
                # Under STED a stain is the dye the STED model depletes: its
                # absorption weighs the lasers, once (the kernel uses the
                # peak cross-section).
                dye = optics.sted.dye(None if dye.is_generic else dye.name)
            weight = dye.detected_fraction(optics.detection_band_nm)
            light = self._light
            if light is not None and not dye.is_generic:
                if parts is None:
                    parts = [(laser, laser_part(signalDict, laser, self._n, True, states),
                              laser_wavelength(laser, states)) for laser in self._excitation]
                efficiencies = [dye.excitation_efficiency(w) for _, _, w in parts]
                if any(e != 1.0 for e in efficiencies):
                    light = np.zeros(self._n, dtype=np.float32)
                    for (_, part, _), e in zip(parts, efficiencies):
                        light += np.float32(e) * part
            stains.append(_Stain(None if single else k, k, dye, weight, light, channel.z_um))
        return stains

    def describe(self) -> Optional[str]:
        """What a STED scan does in physical terms: each laser's setting as
        power at the sample -- from its power calibration where it has one
        (``calibrationId``), else from the block's full-range powers
        (``excitationPowerUw`` / ``depletionPowerMw``) -- and the effective
        PSF that gives. None for a confocal scan."""
        sted = self.optics.sted
        if sted is None or not self._n or not self._stains:
            return None

        def typical(light):
            if light is None:
                return 1.0
            lit = light[light > 0]
            return float(np.median(lit)) if lit.size else 0.0

        def powers(lasers, full_w, key):
            calibrate = getattr(self._states, 'calibration', None)
            out = []
            for laser in lasers:
                fraction = typical(laser_part(self._signals, replace(laser, efficiency=1.0),
                                              self._n, True, self._states))
                calibration = calibrate(laser.name) if callable(calibrate) else None
                top = calibration.max_power_w if calibration is not None else full_w
                source = (f'calibration {calibration.id}' if calibration is not None
                          else f'mockSample {key}')
                out.append(f'{laser.name} {_watts(fraction * top * laser.efficiency)} '
                           f'({fraction:.0%} of {_watts(top)}, {source})')
            return '; '.join(out) or 'no laser named'

        stain = self._stains[0]
        dye = sted.dye(stain.dye.name if not stain.dye.is_generic else None)
        wavelengths = sted.wavelengths(dye, *self._wavelengths)
        fwhm = sted.resolution_nm(dye.name, typical(stain.light), typical(self._depletion),
                                  *wavelengths[:2])
        return (f'Virtual STED at the sample: excitation '
                f'{powers(self.optics.excitation, sted.excitation_power_uw * 1e-6, "excitationPowerUw")}'
                f'; depletion '
                f'{powers(sted.depletion, sted.depletion_power_mw * 1e-3, "depletionPowerMw")}'
                f'. {dye.name}, {wavelengths[0]:.0f}/{wavelengths[1]:.0f} nm: effective PSF '
                f'{fwhm:.0f} nm FWHM.')

    @property
    def usable(self) -> bool:
        """Whether the scan moves the beam over the sample at all."""
        return any(p is not None for p in self._xy)

    @property
    def unlit(self) -> bool:
        """Whether no excitation light reaches the sample in this scan."""
        return self._light is not None and not np.any(self._light > 0)

    def _at(self, array, index):
        return None if array is None else array[np.minimum(index, array.size - 1)]

    # ------------------------------------------------------------------

    def prebuild(self) -> None:
        """Build the sample's views this scan will look at (one per distinct
        PSF width, or STED setting, as ``__call__`` takes them). The first
        view of a sample takes about a second; done when the scan is armed,
        it is not paid inside the run, where a Stop would have to wait for it.
        Cached for the process."""
        if not self._n:
            return
        index = np.arange(self._n)
        if self.optics.sted is not None:
            for stain in self._stains:
                for ex, st in self._sted_settings(stain, index):
                    self._view(self._sted_kernel(stain, ex, st), stain.view_channel)
            return
        scanZ = self._at(self._z, index)
        for stain in self._stains:
            width = np.full(self._n, self.optics.psf_sigma_um)
            z = scanZ if not stain.z_um else (0.0 if scanZ is None else scanZ) - stain.z_um
            if z is not None:
                width, _ = defocus(np.broadcast_to(z, index.shape), self.optics.psf_sigma_um,
                                   self.optics.rayleigh_um)
            light = self._at(stain.light, index)
            if light is not None and self.optics.physics is not None:
                width = width * self.optics.physics.widening(light.astype(float))
            for s in np.unique(np.round(width, 4)):
                self._view(float(s), stain.view_channel)

    def __call__(self, start: int, count: int) -> np.ndarray:
        """Detector samples ``start`` to ``start + count``. The detector
        samples of one scan sample see the same beam: each scan sample is
        computed once (its bleaching for all of them) and repeated."""
        start, count = int(start), int(count)
        if count <= 0:
            return np.zeros(0)
        first = start // self._per
        index = np.arange(first, (start + count - 1) // self._per + 1)
        weights = (np.minimum((index + 1) * self._per, start + count)
                   - np.maximum(index * self._per, start))
        if self._simple:
            values = self._call_simple(index, weights)
        elif self._bleaching is not None and index.size > self._block:
            # Blocks, so the samples of one see what earlier ones bleached.
            block = self._block
            values = np.concatenate([
                self._call_general(index[offset:offset + block], weights[offset:offset + block])
                for offset in range(0, index.size, block)])
        else:
            values = self._call_general(index, weights)
        return np.repeat(values, weights)

    def _positions(self, index):
        coords = []
        for positions in self._xy:
            if positions is None:
                coords.append(np.zeros(index.size))
            else:
                coords.append(positions[np.minimum(index, positions.size - 1)])
        return coords[0], coords[1]

    def _call_simple(self, index, weights) -> np.ndarray:
        count = index.size
        x, y = self._positions(index)
        light = None
        if self._light is not None:
            light = self._light[np.minimum(index, self._light.size - 1)].astype(float)
        physics = self.optics.physics if light is not None else None

        sigma = np.full(count, self.optics.psf_sigma_um)
        peak = 1.0
        if self._z is not None:
            z = self._z[np.minimum(index, self._z.size - 1)]
            sigma, excitation = defocus(z, self.optics.psf_sigma_um, self.optics.rayleigh_um)
            # The pinhole passes as much less of the defocused light as the
            # excitation peak fell: the confocal peak falls as its square.
            peak = excitation * excitation
        if physics is not None:
            # A saturated focus is wider (lit samples only; unlit read 0).
            sigma = sigma * physics.widening(light)
        signal = np.empty(count)
        if count == 0 or sigma.min() == sigma.max():
            signal[:] = self._view(float(sigma[0]) if count else 1.0).sample(x, y)
        else:
            # One view per distinct PSF (one per plane and power, in practice).
            sigmas, which = np.unique(np.round(sigma, 4), return_inverse=True)
            for k, s in enumerate(sigmas):
                hit = which == k
                signal[hit] = self._view(float(s)).sample(x[hit], y[hit])
        if self._bleaching is not None:
            signal *= self._bleaching.survival(x, y)

        if physics is not None:
            emitted = peak * physics.emission(light)
            signal = emitted * signal + physics.background(light)
        else:
            emitted = peak * (1.0 if light is None else light)
            signal = BACKGROUND + peak * signal
            if light is not None:
                signal *= light
        if self._bleaching is not None:
            self._bleaching.expose(x, y, self._dt * weights * np.broadcast_to(emitted, x.shape))
        return signal

    def _call_general(self, index, weights) -> np.ndarray:
        count = index.size
        x, y = self._positions(index)
        light = self._at(self._light, index)
        light = None if light is None else light.astype(float)
        physics = self.optics.physics if light is not None else None
        scanZ = self._at(self._z, index)
        signal = np.zeros(count)
        emittedTotal = np.zeros(count)
        # Autofluorescence is a uniform layer: under a STED focus it is
        # depleted as the stains are (scaled by the effective PSF's area).
        area = None
        for stain in self._stains:
            # Each plane is as far out of focus as the scan's z puts it.
            z = scanZ
            if stain.z_um:
                z = (0.0 if scanZ is None else scanZ) - stain.z_um
            peak = 1.0
            if z is not None:
                _, excitation = defocus(z, self.optics.psf_sigma_um, self.optics.rayleigh_um)
                # The pinhole passes as much less of the defocused light as
                # the excitation peak fell: the confocal peak falls as its square.
                peak = excitation * excitation
            if self.optics.sted is not None:
                part, stainArea = self._sted_stain(stain, index, x, y, weights)
                signal += stain.weight * peak * part
                area = stainArea if area is None else area
                continue
            if stain.weight <= 0:
                continue
            part, emitted = self._confocal_stain(stain, index, x, y, z, physics)
            signal += stain.weight * peak * part
            emittedTotal += peak * emitted
        lit = 1.0 if light is None else light
        if area is not None:
            # The area of the effective PSF already carries the excitation.
            signal += BACKGROUND * area
            if physics is not None:
                signal += physics.scatter * lit
        elif physics is not None:
            signal += physics.background(light)
        else:
            signal += BACKGROUND * lit
        if self.optics.sted is None and isinstance(self._bleaching, Bleaching):
            self._bleaching.expose(x, y, self._dt * weights * emittedTotal
                                   / max(len(self._stains), 1))
        return signal

    def _confocal_stain(self, stain: _Stain, index, x, y, z, physics):
        light = self._at(stain.light, index)
        light = None if light is None else light.astype(float)
        sigma = np.full(index.size, self.optics.psf_sigma_um)
        if z is not None:
            sigma, _ = defocus(z, self.optics.psf_sigma_um, self.optics.rayleigh_um)
            sigma = np.broadcast_to(sigma, index.shape)
        if physics is not None and light is not None:
            sigma = sigma * physics.widening(light)
        values = np.empty(index.size)
        sigmas, which = np.unique(np.round(sigma, 4), return_inverse=True)
        for k, s in enumerate(sigmas):
            hit = which == k
            values[hit] = self._view(float(s), stain.view_channel).sample(x[hit], y[hit])
        if isinstance(self._bleaching, Bleaching):
            values *= self._bleaching.survival(x, y)
        if light is None:
            return values, np.ones(index.size)
        emitted = physics.emission(light) if physics is not None else light
        return emitted * values, emitted

    # -- STED -----------------------------------------------------------

    def _sted_settings(self, stain: _Stain, index):
        """The quantised (excitation, depletion) settings of these samples."""
        ex = self._at(stain.light, index)
        ex = np.ones(index.size) if ex is None else ex.astype(float)
        st = self._at(self._depletion, index)
        st = np.zeros(index.size) if st is None else st.astype(float)
        pairs = np.stack([_quantise_array(ex), _quantise_array(st)], axis=1)
        return [tuple(int(v) for v in p) for p in np.unique(pairs, axis=0)]

    def _sted_kernel(self, stain: _Stain, ex: int, st: int):
        sted = self.optics.sted
        dye = sted.dye(stain.dye.name if not stain.dye.is_generic else None)
        return sted.kernel(dye, sted.wavelengths(dye, *self._wavelengths), ex, st)

    def _sted_stain(self, stain: _Stain, index, x, y, weights):
        """One stain's STED signal, and the effective PSF's relative area."""
        sted = self.optics.sted
        dye = sted.dye(stain.dye.name if not stain.dye.is_generic else None)
        wavelengths = sted.wavelengths(dye, *self._wavelengths)
        ex = self._at(stain.light, index)
        ex = np.ones(index.size) if ex is None else ex.astype(float)
        st = self._at(self._depletion, index)
        st = np.zeros(index.size) if st is None else st.astype(float)
        exIndex = _quantise_array(ex)
        stIndex = _quantise_array(st)
        values = np.zeros(index.size)
        area = np.zeros(index.size)
        pairs = np.stack([exIndex, stIndex], axis=1)
        settings, which = np.unique(pairs, axis=0, return_inverse=True)
        which = np.asarray(which).ravel()
        bleaching = self._bleaching if not isinstance(self._bleaching, Bleaching) else None
        survival = None if bleaching is None else bleaching.survival(stain.index, x, y)
        for k, (ei, si) in enumerate(settings):
            if sted.level(int(ei)) == 0 and sted.level(int(si)) == 0:
                continue
            hit = which == k
            view = self._view(sted.kernel(dye, wavelengths, int(ei), int(si)),
                              stain.view_channel)
            values[hit] = view.sample(x[hit], y[hit])
            area[hit] = sted.relative_area(dye, wavelengths, int(ei), int(si))
            if bleaching is not None and self._dt:
                bleaching.expose(stain.index, x[hit], y[hit], self._dt * weights[hit],
                                 sted.bleach_kernel(dye, wavelengths, int(ei), int(si),
                                                    bleaching.cell_um))
        if survival is not None:
            values *= survival
        return values, area


def _bleach_block(xy) -> int:
    """Scan samples per bleaching block: the stretch between two turns of
    the scan's fast axis (the one that turns most often) -- half a raster's
    line, a serpentine's line -- within :data:`_BLEACH_BLOCK`."""
    low, high = _BLEACH_BLOCK
    line = None
    for positions in xy:
        if positions is None or positions.size < 3:
            continue
        step = np.diff(positions)
        moving = step[step != 0]
        turns = int(np.count_nonzero(np.diff(np.sign(moving)))) if moving.size > 1 else 0
        if turns:
            # A raster turns twice a line (sweep, return), a serpentine once.
            estimate = positions.size / turns
            line = estimate if line is None else min(line, estimate)
    if line is None:
        return high
    return int(min(high, max(low, line)))


def _physical(lasers, states, full_w: float):
    """``lasers`` with a calibrated one's efficiency scaled so its relative
    intensity is its calibrated power over ``full_w`` (the model's full
    range)."""
    calibrate = getattr(states, 'calibration', None)
    if not callable(calibrate) or not full_w:
        return tuple(lasers)
    out = []
    for laser in lasers:
        calibration = calibrate(laser.name)
        if calibration is not None and calibration.max_power_w > 0:
            laser = replace(laser, efficiency=laser.efficiency * calibration.max_power_w / full_w)
        out.append(laser)
    return tuple(out)


def _watts(power: float) -> str:
    for unit, scale in (('W', 1.0), ('mW', 1e-3), ('uW', 1e-6)):
        if abs(power) >= scale or unit == 'uW':
            return f'{power / scale:.3g} {unit}'
    return f'{power:.3g} W'


def _quantise_array(values: np.ndarray) -> np.ndarray:
    """Power fractions -> STED kernel indices (``StedOptics.quantise``)."""
    from .sted import POWER_QUANTUM
    out = np.full(values.shape, -10 ** 6, dtype=np.int64)
    lit = values > 1e-6
    out[lit] = np.rint(np.log(values[lit]) / np.log(POWER_QUANTUM)).astype(np.int64)
    return out


def unlit_message(lasers) -> str:
    """What the mock tells a user whose scan lights nothing."""
    names = ', '.join(f'"{laser.name}"' for laser in lasers)
    return (f'Mock sample: no excitation light reaches it in this scan -- {names} '
            f'off or at zero power. Lasers start off and at their lowest power, as '
            f'on the instrument: raise one in the Laser widget (or the scan\'s '
            f'channel power) to see the sample.')


__all__ = ['MODALITIES', 'PointScanOptics', 'PointScanSignal', 'unlit_message']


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
