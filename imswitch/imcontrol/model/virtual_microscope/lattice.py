"""Camera frames of the synthetic sample under a MoNaLISA foci lattice.

A mock camera in a MoNaLISA setup otherwise shows noise that does not depend
on where the scan put the sample: the lattice cannot be found in it and a
reconstruction shows nothing. With a ``mockSample`` block in the camera's
``managerProperties`` each frame instead shows a square lattice of foci,
fixed on the camera (the microlens array is in the illumination path), each
as bright as the :class:`MockSample` under it. The scan moves the sample
(stage scanning): the sample point under a focus is the focus position minus
the stage position at that frame's camera trigger, read from the scan's own
analog waveforms. A scan over one lattice period therefore samples the whole
field, and the real MoNaLISA reconstruction recovers the sample from it.

The optics, per frame, from what the scan's signals say happened before and
during that frame (:func:`trigger_conditions`):

* Each focus excites the sample through a Gaussian excitation PSF
  (``excitationFwhmUm``, default 200 nm). Its light is collected from the
  emitters it excites and imaged through the detection PSF: the spot is
  centred on the excited emitters, not on the focus, so it moves with the
  specimen as an image-scanning microscope's spots do. ``spotSigmaUm`` is
  the spot of the confocal readout in focus, as the frames show it; the
  detection PSF is what that leaves after the excitation PSF.
* With ``switching`` the emitters are reversibly switchable (RESOLFT):
  the ON pulses switch them on, the OFF pulses -- a standing-wave pattern
  whose zeros are the foci -- switch them off everywhere but at the foci,
  and the readout switches some of them off as it reads them. Around a
  zero the ON probability is Gaussian, so the effective PSF is the
  excitation PSF narrowed by sqrt(1 + zeta pi^2 sigma^2 / period^2), zeta
  the OFF dose: the RESOLFT mode of a scan reconstructs sharper than its
  confocal mode, from the TTLs alone.
* ``excitation`` names the readout lasers: a frame is as bright as their
  light over its exposure -- TTL, power and, outside a scan, their set
  on/off state and power (``_mock_optics.py``). The fluorophores saturate
  (``saturationPower``): emission levels off, the focus widens, while a
  scatter background (``scatterBackground``) keeps growing with the light,
  and the readout switches emitters off as fast as they emit. Each switching
  laser's power acts on its own step: the ON dose sets how many are on, the
  OFF dose the resolution. A ``zAxis`` defocuses.
* Photon (Poisson) noise on photoelectrons, counted at
  ``electronsPerCount``, then a constant ``offsetCounts`` and Gaussian
  ``readNoiseCounts``, as an sCMOS camera reads; ``bleachHalfLifeS``
  bleaches the sample where the foci expose it, in scan order, and a
  switchable dye fatigues: per cycle, per cycle the OFF light's
  back-switching drives, and per e-fold of ON light (``fatigueOnDose``).

Approximations, to stay at tens of ms per 512x512 frame: every focus's spot
is one Gaussian (its centre and width taken from the first moments of the
excited emitters, not their full image); a focus sees only its own zero of
the OFF pattern; the switching state at the focus centre is carried from
frame to frame as one number, not per emitter; and the live view (no scan)
shows the sample in its confocal readout. The camera centre is the sample
origin.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Mapping, Optional, Tuple

import numpy as np
from scipy import ndimage

from .illumination import (
    Laser, LaserStates, axis_um, laser_light, laser_wavelength, parse_lasers,
)
from .photophysics import (
    RAYLEIGH_UM, Bleaching, Photophysics, defocus, parse_bleach_half_life,
)
from .sample import MockSample
from .specimen import BACKGROUND, FWHM_PER_SIGMA

#: Square stamp half-width per focus, in spot sigmas.
_STAMP_SIGMAS = 3.0
#: Scan clock when the scan does not say (``scan_time_step``), Hz.
_DEFAULT_SCAN_RATE_HZ = 100_000.0
#: Default saturationPower of the camera's readout: the light of one laser is
#: spread over thousands of foci, so they saturate later than a point scan's.
CAMERA_SATURATION = 0.3
#: Readout of a frame that collects ``peakCounts`` (the shipped profile's
#: 1 ms); a longer readout collects more, as many photons as it reads.
REFERENCE_READOUT_S = 1e-3
#: Side of the field the lasers light, µm (``illuminatedFieldUm``): a
#: calibrated laser's power over it is the intensity at the pattern's maxima
#: (the foci, the OFF maxima) -- the intensities published MoNaLISA
#: protocols state, which their pulse lengths are matched to.
ILLUMINATED_FIELD_UM = 40.0


@dataclass(frozen=True)
class Switching:
    """Reversible ON/OFF switching (``mockSample`` ``"switching"``).

    Rates are per ms of light at full laser range: ``onPerMs`` switches on
    at an ON focus, ``offPerMs`` is the OFF pattern's dose rate at its
    maxima, and ``readoutPerMs`` switches off at a readout focus while
    reading out. For a dye with a switching state model (rsEGFP2) and
    calibrated lasers, a rate the block does not set is the model's at the
    laser's calibrated intensity (:meth:`MockLattice.switching_for`).
    """

    on: Tuple[Laser, ...]
    off: Tuple[Laser, ...]
    on_per_ms: float = 5.0
    off_per_ms: float = 5.0
    readout_per_ms: float = 0.3
    #: The rates the block sets itself (``on``, ``off``, ``readout``).
    given: Tuple[str, ...] = ()

    @classmethod
    def from_property(cls, value) -> Optional['Switching']:
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise ValueError('mockSample "switching" is {"on": [<lasers>], "off": [<lasers>]}')
        switching = cls(
            on=parse_lasers(value.get('on'), 'switching.on'),
            off=parse_lasers(value.get('off'), 'switching.off'),
            on_per_ms=float(value.get('onPerMs', cls.on_per_ms)),
            off_per_ms=float(value.get('offPerMs', cls.off_per_ms)),
            readout_per_ms=float(value.get('readoutPerMs', cls.readout_per_ms)),
            given=tuple(role for role, key in (('on', 'onPerMs'), ('off', 'offPerMs'),
                                               ('readout', 'readoutPerMs')) if key in value),
        )
        if min(switching.on_per_ms, switching.off_per_ms, switching.readout_per_ms) < 0:
            raise ValueError('mockSample "switching" rates must not be negative')
        return switching


@dataclass(frozen=True)
class FrameConditions:
    """What a frame saw: where the sample was and what the light had done."""

    stage_um: Tuple[float, float] = (0.0, 0.0)
    #: Defocus, µm (0 in focus).
    z_um: float = 0.0
    #: Readout intensity over the exposure (1: efficiency 1 at full range).
    readout: float = 1.0
    #: Fraction of the emitters at a focus centre that are ON (and the
    #: readout's own off-switching during the exposure taken out).
    on_fraction: float = 1.0
    #: OFF dose at the OFF pattern's maxima (0: no OFF pulse).
    zeta: float = 0.0
    #: Seconds of emission at nominal brightness, for photobleaching.
    readout_s: float = 0.0
    #: Share of the emitters in a focus's ON spot that this frame's ON pulse
    #: put through a switching cycle, for fatigue (without an OFF step).
    cycles: float = 0.0
    #: ON dose at an ON focus centre, e-folds (0: no ON pulse).
    on_dose: float = 0.0
    #: How long the frame reads out, s: counts grow with it.
    exposure_s: float = REFERENCE_READOUT_S
    #: OFF dose this frame's own OFF light gave at the pattern's maxima,
    #: e-folds: it back-switches the residual share of what it lights, and
    #: each such molecule goes through a cycle.
    off_dose: float = 0.0
    #: A live frame: the light acted all through it, ``cycles`` counts the
    #: cycles at a focus centre (not the share one ON pulse cycled).
    continuous: bool = False


@dataclass(frozen=True)
class MockLattice:
    """The sample, the foci lattice and the camera that images it."""

    sample: MockSample
    period_um: float = 0.72
    angle_deg: float = 0.0
    #: Spot sigma on the camera for the confocal readout in focus, µm.
    spot_sigma_um: float = 0.12
    peak_counts: float = 2000.0
    offset_counts: float = 100.0
    read_noise_counts: float = 1.5
    #: Photoelectrons per camera count (an ORCA-Flash4.0: about 0.46);
    #: 1 reads photoelectrons as counts.
    electrons_per_count: float = 1.0
    #: Excitation PSF sigma of a focus, µm (FWHM 200 nm: a 488 nm focus near
    #: the diffraction limit).
    excitation_sigma_um: float = 0.2 / FWHM_PER_SIGMA
    rayleigh_um: float = RAYLEIGH_UM
    #: Axial response of a focus for a specimen in planes, FWHM µm (the
    #: Omp25 sample's reference model: 412 nm).
    axial_fwhm_um: float = 0.412
    #: Period of the OFF standing waves, µm; None: half the lattice period
    #: (MoNaLISA's OFF pattern is finer than its foci, with a zero on each).
    off_period_um: Optional[float] = None
    excitation: Tuple[Laser, ...] = ()
    switching: Optional[Switching] = None
    bleach_half_life_s: Optional[float] = None
    physics: Optional[Photophysics] = None
    #: RSFP switching contrast: the share of the ON signal the OFF light
    #: leaves (back-switching, off-state fluorescence); 0 for a perfect switch.
    residual: float = 0.0
    #: Switching cycles that lose half the emitters (RSFP fatigue); None: none.
    fatigue_cycles: Optional[float] = None
    #: ON light, in e-folds of ON switching, that loses half the emitters it
    #: reaches (rsEGFP2's fatigue is mainly the 405 nm dose); None: none.
    fatigue_on_dose: Optional[float] = None
    #: The switchable dye's state model (rsEGFP2: SMIS's), for switching
    #: rates from calibrated lasers; None: the ``switching`` rates as given.
    rsfp: Optional[object] = None
    #: Side of the lit field, µm (``illuminatedFieldUm``).
    field_um: float = ILLUMINATED_FIELD_UM
    _foci_cache: dict = field(default_factory=dict, compare=False, repr=False)

    @classmethod
    def from_property(cls, value) -> Optional['MockLattice']:
        """The camera's ``mockSample`` manager property; None when absent.

        Takes the point-scan keys (``axes``, ``seed``, ``preset``, ``zAxis``,
        ``focusUm``, ``image``) plus the optional ``latticePeriodUm``,
        ``latticeAngleDeg``, ``spotSigmaUm``, ``excitationFwhmUm``,
        ``rayleighRangeUm``, ``axialFwhmUm``, ``peakCounts``, ``offsetCounts``,
        ``readNoiseCounts``, ``excitation`` (with ``saturationPower`` and
        ``scatterBackground``), ``switching`` and ``bleachHalfLifeS``. With
        ``switching``, ``switchingResidual`` and ``fatigueCycles`` default to
        the switchable dye's (rsEGFP2: 2.5 %, about 2000 cycles), ``fluorophore``
        naming the dye of a specimen that names none; its switching rates come
        from its state model at the lasers' calibrated intensities over
        ``illuminatedFieldUm`` (40 µm) where they are calibrated.
        """
        sample = MockSample.from_property(value)
        if sample is None:
            return None
        assert isinstance(value, Mapping)
        fwhm = value.get('excitationFwhmUm')
        lattice = cls(
            sample=sample,
            period_um=float(value.get('latticePeriodUm', cls.period_um)),
            angle_deg=float(value.get('latticeAngleDeg', cls.angle_deg)),
            spot_sigma_um=float(value.get('spotSigmaUm', cls.spot_sigma_um)),
            peak_counts=float(value.get('peakCounts', cls.peak_counts)),
            offset_counts=float(value.get('offsetCounts', cls.offset_counts)),
            read_noise_counts=float(value.get('readNoiseCounts', cls.read_noise_counts)),
            electrons_per_count=float(value.get('electronsPerCount', cls.electrons_per_count)),
            excitation_sigma_um=(cls.excitation_sigma_um if fwhm is None
                                 else float(fwhm) / FWHM_PER_SIGMA),
            rayleigh_um=float(value.get('rayleighRangeUm', cls.rayleigh_um)),
            axial_fwhm_um=float(value.get('axialFwhmUm', cls.axial_fwhm_um)),
            off_period_um=(None if value.get('offPeriodUm') is None
                           else float(value['offPeriodUm'])),
            excitation=parse_lasers(value.get('excitation'), 'excitation'),
            switching=Switching.from_property(value.get('switching')),
            bleach_half_life_s=parse_bleach_half_life(value),
            physics=Photophysics.from_property(value, saturation=CAMERA_SATURATION),
        )
        if (lattice.switching is not None and lattice.physics is not None
                and 'saturationPower' not in value):
            # An RSFP's readout does not saturate its excitation (I_sat is
            # MW/cm^2, the readout kW/cm^2): its signal levels off because
            # the readout switches it off -- the photon budget per cycle.
            lattice = replace(lattice, physics=replace(lattice.physics, saturation=None))
        if lattice.off_period_um is not None and lattice.off_period_um <= 0:
            raise ValueError('mockSample "offPeriodUm" must be positive')
        if lattice.switching is not None:
            dye = _switching_dye(sample, value.get('fluorophore'))
            residual = value.get('switchingResidual',
                                 dye.switching_residual if dye is not None else 0.0)
            fatigue = value.get('fatigueCycles',
                                dye.fatigue_cycles if dye is not None else None)
            onDose = value.get('fatigueOnDose',
                               getattr(dye, 'fatigue_on_dose', None) if dye is not None else None)
            lattice = replace(lattice, residual=float(residual or 0.0),
                              fatigue_cycles=None if not fatigue else float(fatigue),
                              fatigue_on_dose=None if not onDose else float(onDose),
                              rsfp=getattr(dye, 'rsfp', None),
                              field_um=float(value.get('illuminatedFieldUm',
                                                       ILLUMINATED_FIELD_UM)))
            if lattice.field_um <= 0:
                raise ValueError('mockSample "illuminatedFieldUm" must be positive')
            if not 0 <= lattice.residual < 1 or (lattice.fatigue_cycles is not None
                                                  and lattice.fatigue_cycles <= 0):
                raise ValueError('mockSample "switchingResidual" is 0 to 1 and '
                                 '"fatigueCycles" positive')
        if lattice.period_um <= 0 or lattice.spot_sigma_um <= 0:
            raise ValueError('mockSample "latticePeriodUm" and "spotSigmaUm" must be positive')
        if lattice.excitation_sigma_um <= 0 or lattice.rayleigh_um <= 0:
            raise ValueError('mockSample "excitationFwhmUm" and "rayleighRangeUm" must be positive')
        if lattice.read_noise_counts < 0:
            raise ValueError('mockSample "readNoiseCounts" must not be negative')
        if lattice.electrons_per_count <= 0:
            raise ValueError('mockSample "electronsPerCount" must be positive')
        if lattice.fatigue_on_dose is not None and lattice.fatigue_on_dose <= 0:
            raise ValueError('mockSample "fatigueOnDose" must be positive')
        return lattice

    def switching_for(self, states: Optional[LaserStates] = None) -> Optional[Switching]:
        """The switching rates for the lasers as they are: a rate the block
        does not set is the dye's state model's (:class:`.RsfpStates`) at its
        lasers' calibrated intensity at full range -- their power over the lit
        field -- where every laser of that step has a calibration."""
        switching = self.switching
        if switching is None or self.rsfp is None or states is None:
            return switching
        rates = {}
        for role, lasers, rate in (('on', switching.on, self.rsfp.on_rate),
                                   ('off', switching.off, self.rsfp.off_rate),
                                   ('readout', self.excitation, self.rsfp.off_rate)):
            if role in switching.given or not lasers:
                continue
            perLaser = [self._rate_at_full(laser, states, rate) for laser in lasers]
            if all(r is not None for r in perLaser):
                rates[f'{role}_per_ms'] = sum(perLaser) / len(perLaser)
        return replace(switching, **rates) if rates else switching

    def _rate_at_full(self, laser: Laser, states, rate) -> Optional[float]:
        calibrate = getattr(states, 'calibration', None)
        calibration = calibrate(laser.name) if callable(calibrate) else None
        wavelength = laser_wavelength(laser, states)
        if calibration is None or not calibration.max_power_w or not wavelength:
            return None
        intensity_w_cm2 = calibration.max_power_w / (self.field_um * 1e-4) ** 2
        return float(rate(wavelength, intensity_w_cm2))

    def describe_switching(self, states: Optional[LaserStates] = None) -> Optional[str]:
        """The switching rates a scan runs with, and where they come from."""
        switching = self.switching_for(states)
        if switching is None:
            return None
        source = ("the dye's switching model (SMIS) at the lasers' calibrated intensities "
                  f"over {self.field_um:g} um" if switching != self.switching
                  else 'mockSample "switching"')

        def rate(per_ms, lasers):
            # As the lasers act: times their efficiency (the block's).
            efficiency = [laser.efficiency for laser in lasers] or [1.0]
            return per_ms * sum(efficiency) / len(efficiency)

        return (f'Virtual MoNaLISA switching at full laser range: ON '
                f'{rate(switching.on_per_ms, switching.on):.3g}/ms, '
                f'OFF {rate(switching.off_per_ms, switching.off):.3g}/ms at the OFF maxima, readout '
                f'{rate(switching.readout_per_ms, self.excitation):.3g}/ms ({source}); '
                f'{self.residual:.1%} stays on '
                f'under the OFF light.')

    @property
    def off_period(self) -> float:
        """The OFF standing waves' period, µm."""
        return self.off_period_um if self.off_period_um else 0.5 * self.period_um

    def foci_um(self, shape, pixel_um):
        """Foci centres on a ``(rows, cols)`` frame, µm from its centre, as (x, y)."""
        rows, cols = (int(v) for v in shape)
        key = (rows, cols, float(pixel_um))
        cached = self._foci_cache.get(key)
        if cached is not None:
            return cached
        half = 0.5 * np.hypot(rows, cols) * float(pixel_um) + self.period_um
        n = int(np.ceil(half / self.period_um))
        i, j = np.meshgrid(np.arange(-n, n + 1), np.arange(-n, n + 1), indexing='ij')
        # Half a period off the centre, so the centre pixel is not a focus.
        u = (j.ravel() + 0.5) * self.period_um
        v = (i.ravel() + 0.5) * self.period_um
        angle = np.deg2rad(self.angle_deg)
        x = u * np.cos(angle) - v * np.sin(angle)
        y = u * np.sin(angle) + v * np.cos(angle)
        inside = (np.abs(x) <= 0.5 * cols * pixel_um) & (np.abs(y) <= 0.5 * rows * pixel_um)
        foci = (x[inside], y[inside])
        self._foci_cache[key] = foci
        return foci

    # ------------------------------------------------------------------
    # One frame
    # ------------------------------------------------------------------

    @property
    def detection_sigma_um(self) -> float:
        """Detection PSF sigma (the image of one emitter), µm.

        What the confocal spot leaves after the excitation PSF; at least a
        quarter of the spot, for a spot set narrower than the excitation.
        """
        return math.sqrt(max(self.spot_sigma_um ** 2 - self.excitation_sigma_um ** 2,
                             (0.25 * self.spot_sigma_um) ** 2))

    def effective_sigma_um(self, conditions: FrameConditions = FrameConditions()):
        """Effective excitation PSF sigma, and the excitation peak, for a frame."""
        sigma, peak = defocus(conditions.z_um, self.excitation_sigma_um, self.rayleigh_um)
        sigma, peak = float(sigma), float(peak)
        if self.physics is not None:
            # A saturated focus is wider, before the OFF pattern trims it.
            sigma *= float(self.physics.widening(conditions.readout))
        if conditions.zeta > 0:
            # ON probability exp(-zeta (sin^2(pi dx/p) + sin^2(pi dy/p)) / 2),
            # Gaussian around a zero of the OFF pattern.
            sigma = 1.0 / math.sqrt(sigma ** -2 + conditions.zeta * math.pi ** 2
                                    / self.off_period ** 2)
        return sigma, peak

    def view_of(self, conditions: FrameConditions):
        """(sigma, peak, plane weights) of the view a frame reads. For a
        specimen in planes the axial response picks what is in focus, and the
        focus itself does not widen."""
        weights = self.sample.specimen.axial_weights(conditions.z_um, self.axial_fwhm_um)
        if weights is not None:
            conditions = replace(conditions, z_um=0.0)
        width, peak = self.effective_sigma_um(conditions)
        return width, peak, weights

    def foci(self, x_um, y_um, conditions: FrameConditions = FrameConditions(),
             survival=None):
        """What the foci at sample points ``(x, y)`` collect.

        Returns the relative brightness of each spot (1: the brightest
        structure in focus, in the confocal readout), the offset of its
        centre from the focus (the centroid of the emitters it excites, µm)
        and the spot sigma on the camera, µm. ``survival``, when given, is
        the fraction of fluorophores bleaching left at each point.
        """
        width, peak, weights = self.view_of(conditions)
        view = self.sample.view(width, weights)
        sigma = view.sigma_um           # the view's own, within 2 % of it
        x_um = np.asarray(x_um, dtype=float)
        y_um = np.asarray(y_um, dtype=float)
        signal, gx, gy = _with_gradient(view, x_um, y_um)
        if self.residual and conditions.zeta > 0:
            # The OFF light leaves a share of the emitters on everywhere it
            # falls: that share reads as the confocal focus, not the narrowed.
            wide, _, _ = self.view_of(replace(conditions, zeta=0.0))
            wideSignal, wgx, wgy = _with_gradient(self.sample.view(wide, weights), x_um, y_um)
            keep = 1.0 - self.residual
            signal = keep * signal + self.residual * wideSignal
            gx = keep * gx + self.residual * wgx
            gy = keep * gy + self.residual * wgy
        switchable = peak * conditions.on_fraction
        if self.physics is not None:
            switchable = switchable * float(self.physics.emission(conditions.readout))
        else:
            switchable = switchable * conditions.readout
        if survival is not None:
            switchable = switchable * survival
        emitters = switchable * signal
        total = emitters
        # Centroid of a Gaussian-weighted density: sigma^2 grad(V) / V.
        weight = np.maximum(total, 1e-12)
        dx = np.clip(sigma ** 2 * switchable * gx / weight, -2 * sigma, 2 * sigma)
        dy = np.clip(sigma ** 2 * switchable * gy / weight, -2 * sigma, 2 * sigma)
        detection = self.detection_sigma_um * math.sqrt(
            1.0 + (conditions.z_um / self.rayleigh_um) ** 2)
        spot = math.hypot(detection, width)
        return total, dx, dy, spot

    def background(self, conditions: FrameConditions) -> float:
        """The background of a frame, relative like a focus's brightness: the
        autofluorescence and the scatter the readout light raises at a focus
        (``scatterBackground``), in proportion to the light."""
        if self.physics is not None:
            return float(self.physics.background(conditions.readout))
        return BACKGROUND * conditions.readout

    def background_photons(self, pixel_um, conditions: FrameConditions) -> float:
        """Background photons per pixel: what each focus raises is spread over
        its lattice cell -- out of focus, the light of thousands of foci
        overlaps into a haze, flat on the camera -- with the photons it would
        have put in a spot at the focus (a spot of ``peakCounts`` times the
        background at its peak, over the cell). Only structure shows the
        lattice."""
        reference = math.hypot(self.detection_sigma_um, self.excitation_sigma_um)
        spread = 2.0 * math.pi * reference ** 2 / self.period_um ** 2
        return (self.peak_counts * self.background(conditions) * spread
                * (conditions.exposure_s / REFERENCE_READOUT_S))

    def expected_photons(self, shape, pixel_um, conditions: FrameConditions,
                         bleaching: Optional[Bleaching] = None) -> np.ndarray:
        """Mean detected photons per pixel of a frame (no camera offset)."""
        rows, cols = (int(v) for v in shape)
        pixel_um = float(pixel_um)
        stage = conditions.stage_um
        fx, fy = self.foci_um(shape, pixel_um)
        flat = self.background_photons(pixel_um, conditions)
        if fx.size == 0:
            return np.full((rows, cols), flat, dtype=np.float64)
        sx, sy = fx - stage[0], fy - stage[1]
        survival = None if bleaching is None else bleaching.survival(sx, sy)
        brightness, dx, dy, spot = self.foci(sx, sy, conditions, survival)
        # The confocal readout in focus peaks at peakCounts for brightness 1;
        # a narrower or wider spot keeps its photons.
        reference = math.hypot(self.detection_sigma_um, self.excitation_sigma_um)
        amplitude = self.peak_counts * brightness * (reference / spot) ** 2
        # Photons accumulate over the readout (the readout's switching is in
        # the ON fraction): a frame read twice as long collects twice the
        # background and up to twice the signal.
        amplitude = amplitude * (conditions.exposure_s / REFERENCE_READOUT_S)

        # Spot centres in pixel coordinates (column, row).
        cx = (fx + dx) / pixel_um + 0.5 * (cols - 1)
        cy = (fy + dy) / pixel_um + 0.5 * (rows - 1)
        sigma_px = spot / pixel_um
        r = max(1, int(np.ceil(_STAMP_SIGMAS * sigma_px)))
        d = np.arange(-r, r + 1, dtype=np.float32)
        col0 = np.rint(cx).astype(np.int64)
        row0 = np.rint(cy).astype(np.int64)
        scale = np.float32(-0.5 / sigma_px ** 2)
        gx = np.exp(scale * (d[None, :] - (cx - col0).astype(np.float32)[:, None]) ** 2)
        gy = np.exp(scale * (d[None, :] - (cy - row0).astype(np.float32)[:, None]) ** 2)
        gy *= amplitude.astype(np.float32)[:, None]
        weights = gy[:, :, None] * gx[:, None, :]
        # Stamped on a frame padded by more than a stamp and a spot's shift,
        # so no stamp needs clipping; the padding is cut off after.
        pad = 2 * r + 2
        width = cols + 2 * pad
        steps = np.arange(-r, r + 1)
        offsets = (steps[:, None] * width + steps[None, :]).ravel()
        base = (np.clip(row0, -r - 1, rows + r) + pad) * width \
            + np.clip(col0, -r - 1, cols + r) + pad
        index = (base[:, None] + offsets[None, :]).ravel()
        padded = np.bincount(index, weights.ravel(), minlength=(rows + 2 * pad) * width)
        return padded.reshape(rows + 2 * pad, width)[pad:pad + rows, pad:pad + cols] + flat

    def expected_counts(self, shape, pixel_um, stage_um=(0.0, 0.0),
                        conditions: Optional[FrameConditions] = None,
                        bleaching: Optional[Bleaching] = None) -> np.ndarray:
        """Noise-free frame (float counts) with the stage at ``stage_um`` (x, y)."""
        if conditions is None:
            conditions = FrameConditions(stage_um=tuple(stage_um))
        return (self.expected_photons(shape, pixel_um, conditions, bleaching)
                / self.electrons_per_count + self.offset_counts)

    def exposure(self, shape, pixel_um, conditions: FrameConditions):
        """Sample points the foci of a frame exposed, and for how long (s).

        For photobleaching: what is ON is what bleaches.
        """
        fx, fy = self.foci_um(shape, pixel_um)
        _, peak = self.effective_sigma_um(conditions)
        seconds = conditions.readout_s * peak * conditions.on_fraction
        return fx - conditions.stage_um[0], fy - conditions.stage_um[1], seconds


    def scan_light(self, shape, pixel_um, frames, cell_um: float):
        """The light of many frames at once, for bleaching and fatigue:
        ``(bleach, fatigue)``, each ``(x, y, dose)`` on a grid of ``cell_um``
        or None. Every frame lights the same pattern around every focus,
        shifted by its stage position; summed once around one focus (on the
        grid, rounded) and added at every focus, a scan of hundreds of
        frames costs about one frame's exposure."""
        fx, fy = self.foci_um(shape, pixel_um)
        if fx.size == 0 or not frames:
            return None, None, 0.0

        from .specimen import FIELD_HALF_UM
        gx, gy = (fx + FIELD_HALF_UM) / cell_um, (fy + FIELD_HALF_UM) / cell_um
        base_x, base_y = np.floor(gx), np.floor(gy)
        # Foci of a lattice sit at a few offsets within a grid cell; grouped by
        # it (to a tenth of a cell), each point is rounded to the grid once.
        quant = 10
        qx = np.rint((gx - base_x) * quant).astype(np.int64)
        qy = np.rint((gy - base_y) * quant).astype(np.int64)
        group = qy * (quant + 1) + qx

        def spread(rel_x, rel_y, dose):
            """Sum ``dose`` at positions relative to a focus, on the grid, for
            each group of foci, and put it at every focus of the group."""
            keep = dose > 0
            if not np.any(keep):
                return None
            rx, ry, w = rel_x[keep] / cell_um, rel_y[keep] / cell_um, dose[keep]
            xs, ys, ds = [], [], []
            for g in np.unique(group):
                members = np.flatnonzero(group == g)
                ox, oy = qx[members[0]] / quant, qy[members[0]] / quant
                ix = np.rint(ox + rx).astype(np.int64)
                iy = np.rint(oy + ry).astype(np.int64)
                width = ix.max() - ix.min() + 1
                total = np.bincount((iy - iy.min()) * width + (ix - ix.min()), w)
                used = np.flatnonzero(total)
                ux, uy = used % width + ix.min(), used // width + iy.min()
                xs.append(((base_x[members, None] + ux[None, :]) * cell_um - FIELD_HALF_UM).ravel())
                ys.append(((base_y[members, None] + uy[None, :]) * cell_um - FIELD_HALF_UM).ravel())
                ds.append(np.broadcast_to(total[used], (members.size, used.size)).ravel())
            return np.concatenate(xs), np.concatenate(ys), np.concatenate(ds)

        stage_x = np.array([c.stage_um[0] for c in frames])
        stage_y = np.array([c.stage_um[1] for c in frames])
        seconds = np.array([c.readout_s * self.effective_sigma_um(c)[1] * c.on_fraction
                            for c in frames])
        bleach = spread(-stage_x, -stage_y, seconds)
        fatigue = None
        if self.fatigue_cycles:
            ox, oy, spot = self._on_spot(cell_um)
            parts = []
            for c, sx, sy in zip(frames, stage_x, stage_y):
                lost = self._fatigue_around_focus(c, spot)
                if lost is not None:
                    parts.append((ox - sx, oy - sy, lost))
            if parts:
                fatigue = spread(np.concatenate([p[0] for p in parts]),
                                 np.concatenate([p[1] for p in parts]),
                                 np.concatenate([p[2] for p in parts]))
        everywhere = float(sum(self.fatigue_everywhere(c) for c in frames))
        return bleach, fatigue, everywhere

    def _on_spot(self, step_um):
        """Points around an ON focus on a grid of ``step_um`` (x, y), and the
        ON light at each, relative to the centre. The ON focus (405 nm) is
        narrower than the 488 nm readout's."""
        sigma = self.excitation_sigma_um * 405.0 / 488.0
        reach = int(np.ceil(3 * sigma / step_um))
        d = np.arange(-reach, reach + 1) * step_um
        ox, oy = (v.ravel() for v in np.meshgrid(d, d))
        return ox, oy, np.exp(-0.5 * (ox ** 2 + oy ** 2) / sigma ** 2)

    def _fatigue_around_focus(self, conditions: FrameConditions, spot):
        """Half-lives of fatigue a frame costs at the points of an ON spot
        (``spot``: the ON light there, relative), None for none: the cycles
        it drove there, over ``fatigue_cycles``, and its ON light itself,
        over ``fatigue_on_dose``. With an OFF step everything the ON light
        switches back on was off (but the residual), so a point at ON
        intensity g cycles 1 - exp(-dose g); without one only what the
        readout switched off at the focus does; a live frame counts the
        cycles its light drove all through it."""
        if conditions.zeta > 0 and conditions.on_dose > 0 and not conditions.continuous:
            cycled = (1.0 - self.residual) * (1.0 - np.exp(-conditions.on_dose * spot))
        else:
            cycled = conditions.cycles * spot
        lost = cycled / self.fatigue_cycles
        if self.fatigue_on_dose and conditions.on_dose > 0:
            lost = lost + conditions.on_dose * spot / self.fatigue_on_dose
        return lost if np.any(lost > 0) else None

    def fatigue_everywhere(self, conditions: FrameConditions) -> float:
        """Half-lives of fatigue a frame's OFF light costs everywhere: the OFF
        light switches back on the residual share of what it lights and off
        again -- a cycle each, ``residual / (1 - residual)`` per e-fold of
        its dose (the photostationary balance the residual is) -- over the
        pattern's mean, half the dose at its maxima. The scan moves every
        point through the pattern, so it is even over the field."""
        if not self.fatigue_cycles or conditions.off_dose <= 0 or not 0 < self.residual < 1:
            return 0.0
        cycles = 0.5 * conditions.off_dose * self.residual / (1.0 - self.residual)
        return cycles / self.fatigue_cycles

    def fatigue_exposure(self, shape, pixel_um, conditions: FrameConditions):
        """Sample points a frame's switching light reached around each
        focus, and the half-lives of fatigue it cost them
        (:meth:`_fatigue_around_focus`); None for none. What its OFF light
        costs everywhere is :meth:`fatigue_everywhere`."""
        if not self.fatigue_cycles or (conditions.cycles <= 0 and conditions.on_dose <= 0):
            return None
        ox, oy, spot = self._on_spot(Bleaching.CELL_UM)
        lost = self._fatigue_around_focus(conditions, spot)
        if lost is None:
            return None
        fx, fy = self.foci_um(shape, pixel_um)
        x = (fx - conditions.stage_um[0])[:, None] + ox[None, :]
        y = (fy - conditions.stage_um[1])[:, None] + oy[None, :]
        return x.ravel(), y.ravel(), np.broadcast_to(lost, x.shape).ravel()


def _with_gradient(view, x_um, y_um):
    """A view's value at the points, and its gradient there."""
    h = view.texel_um
    value = view.sample(x_um, y_um)
    gx = (view.sample(x_um + h, y_um) - view.sample(x_um - h, y_um)) / (2 * h)
    gy = (view.sample(x_um, y_um + h) - view.sample(x_um, y_um - h)) / (2 * h)
    return value, gx, gy


def _switching_dye(sample: MockSample, blockDye):
    """The specimen's reversibly switchable dye, or the block's; None."""
    from . import fluorophores as dyes
    names = [c.fluorophore for c in sample.specimen.channels if c.fluorophore] or [blockDye]
    for name in names:
        dye = dyes.get(name)
        if dye.is_switchable:
            return dye
    return None


class _Survival:
    """Bleaching and fatigue together: the share of emitters left."""

    def __init__(self, *parts):
        self.parts = [p for p in parts if p is not None]

    def survival(self, x_um, y_um):
        left = 1.0
        for part in self.parts:
            left = left * part.survival(x_um, y_um)
        return left


class MockLatticeFrames:
    """Frame source a mock camera draws from: one frame per camera trigger.

    :meth:`setScan` takes the stage position (or the full
    :class:`FrameConditions`) of every camera trigger of the next scan;
    :meth:`nextFrames` renders the next ones in order, and :meth:`liveFrame`
    renders a frame at the last position (the stage at rest, confocal
    readout by the readout lasers as they are set now: on or off, at their
    power, read from ``states`` every frame). ``seed`` makes the camera
    noise reproducible.

    With ``switching`` the live view switches too, as an RSFP does: over
    each exposure the readout light switches emitters off and the ON lasers
    (if they are on) switch them back, from where the last live frame left
    them -- with only the readout laser on, the sample goes dark within a
    few frames, down to the switching residual; with the ON laser on as
    well it settles where the two balance. The OFF lasers switch off all but
    the zeros of their pattern, at the foci: the spots narrow and dim, as
    far as the ON light lets them (it switches back what they switch off).
    """

    #: Exposure of a live frame when the camera does not say, s.
    LIVE_EXPOSURE_S = REFERENCE_READOUT_S

    #: The mock camera takes a frame every frame period, looked at or not
    #: (``hamamatsu_mock``): the live view's frames are taken, so their light
    #: switches the sample. Before, a live look never did, and the RSFP did
    #: not switch off under the readout in the live view (audit 2026-12-18).
    free_running = True

    def __init__(self, lattice: MockLattice, pixel_um: float, seed=None,
                 states: Optional[LaserStates] = None):
        self.lattice = lattice
        self.states = states
        self.pixelUm = float(pixel_um)
        self._conditions = []
        self._cursor = 0
        self._rest = FrameConditions()
        self._rng = np.random.default_rng(seed)
        self._lock = threading.Lock()
        self.bleaching = (Bleaching(lattice.bleach_half_life_s)
                          if lattice.bleach_half_life_s else None)
        # Fatigue in half-lives: cycles / fatigue_cycles.
        self.fatigue = (Bleaching(1.0) if lattice.switching is not None
                        and lattice.fatigue_cycles else None)
        #: Share of the emitters on at a focus between live frames (dark-
        #: adapted, an RSFP like rsEGFP2 is on).
        self._liveOn = 1.0
        #: OFF dose at the OFF maxima the live light has left (0: none).
        self._liveZeta = 0.0
        #: Share of the emitters on at each camera pixel, where the OFF light
        #: falls (between the foci the readout leaves them alone): None until
        #: the OFF light first falls in the live view; with the stage and the
        #: frame it was for.
        self._liveOffOn = None
        self._liveOffKey = None
        #: The OFF light's own fluorescence of the last live frame, photons.
        self._liveOffPhotons = None
        #: When the last live frame was taken (``_clock``), for the light
        #: between frames.
        self._liveClock = None
        self._clock = time.monotonic
        #: Frames of this scan the camera was triggered for, and how many of
        #: them have let their light act (a frame taken does as it is
        #: rendered; the others in the background, as the scan runs).
        self._triggered = 0
        self._lit = 0
        self._shape = None
        #: Which scan the frames are of (a light pass stops at the next).
        self._generation = 0

    #: Triggered frames whose light acts together while a scan runs.
    LIGHT_BATCH = 8

    def triggered(self, n) -> None:
        """The camera was triggered ``n`` times: those frames were exposed,
        and their light acts on the sample whether or not they are taken --
        as the scan runs, so a scan looked at, not recorded, dims as it goes
        (it used to act only when the next scan was set; reported
        2026-12-02)."""
        with self._lock:
            self._triggered += max(0, int(n))
            due = min(self._triggered, len(self._conditions)) - self._lit
        lighting = getattr(self, '_lighting', None)
        if due >= self.LIGHT_BATCH and (lighting is None or not lighting.is_alive()):
            self._light_untaken(wait=False)

    def _take_unlit(self, generation=None):
        """The frames triggered but not yet lit, marked lit: ``(frames,
        shape, pixel_um, generation)``; None for none, or when the scan is
        no longer ``generation``."""
        if self.bleaching is None and self.fatigue is None:
            return None
        with self._lock:
            if generation is not None and generation != self._generation:
                return None
            end = min(self._triggered, len(self._conditions))
            frames = self._conditions[self._lit:end]
            self._lit = max(self._lit, end)
            if not frames or self._shape is None:
                return None
            return frames, self._shape, self.pixelUm, self._generation

    def _light_untaken(self, wait: bool = True) -> None:
        """Let the light of the frames triggered but not taken act, in the
        background, until none is left of this scan: a scan looked at, not
        recorded, still bleaches and fatigues the sample. ``wait``: for the
        last pass to end first (else none starts while one runs); the
        frames due now are taken at once, before a next scan replaces
        them."""
        lighting = getattr(self, '_lighting', None)
        if wait:
            self.settle()
        elif lighting is not None and lighting.is_alive():
            return
        batch = self._take_unlit()
        if batch is None:
            return

        def light():
            current = batch
            while current is not None:
                frames, shape, pixel_um, generation = current
                bleach, fatigue, everywhere = self.lattice.scan_light(
                    shape, pixel_um, frames, Bleaching.CELL_UM)
                if bleach is not None and self.bleaching is not None:
                    self.bleaching.expose(*bleach)
                if self.fatigue is not None:
                    if fatigue is not None:
                        self.fatigue.expose(*fatigue)
                    self.fatigue.expose_everywhere(everywhere)
                current = self._take_unlit(generation)    # what came meanwhile

        self._lighting = threading.Thread(target=light, daemon=True, name='mock-lattice-light')
        self._lighting.start()

    def settle(self, timeout_s: float = 30.0) -> None:
        """Wait until the light of the last scan's untaken frames has acted."""
        thread = getattr(self, '_lighting', None)
        if thread is not None:
            thread.join(timeout_s)

    def setScan(self, positions_um, pixel_um=None, conditions=None) -> None:
        """The frames of the next scan: ``conditions`` per trigger, or just
        the stage ``positions_um`` (x, y) of each."""
        if conditions is None:
            positions = np.asarray(positions_um, dtype=float).reshape(-1, 2)
            conditions = [FrameConditions(stage_um=(float(x), float(y))) for x, y in positions]
        conditions = list(conditions)
        self._light_untaken()               # the last scan's frames nobody took
        with self._lock:
            if pixel_um is not None:
                self.pixelUm = float(pixel_um)
            self._conditions = conditions
            self._generation += 1
            self._cursor = 0
            self._triggered = 0
            self._lit = 0
        # Blur the sample for this scan's PSFs now, not on its first frame.
        views = {self.lattice.view_of(c)[::2] for c in conditions[:64]}
        if views:
            threading.Thread(target=lambda: [self.lattice.sample.view(s, w) for s, w in views],
                             daemon=True, name='mock-sample').start()

    def _render(self, shape, conditions, bleach=False, extra=None) -> np.ndarray:
        lattice = self.lattice
        self._shape = tuple(int(v) for v in shape)
        survival = (self.bleaching if self.fatigue is None
                    else _Survival(self.bleaching, self.fatigue))
        photons = lattice.expected_photons(shape, self.pixelUm, conditions, survival)
        if extra is not None and extra.shape == photons.shape:
            photons = photons + extra
        frame = self._rng.poisson(photons).astype(np.float32)
        if lattice.electrons_per_count != 1.0:
            frame *= np.float32(1.0 / lattice.electrons_per_count)
        if lattice.read_noise_counts:
            noise = self._rng.standard_normal(frame.shape, dtype=np.float32)
            noise *= np.float32(lattice.read_noise_counts)
            frame += noise
        frame += np.float32(lattice.offset_counts)
        if bleach and self.bleaching is not None:
            self.bleaching.expose(*lattice.exposure(shape, self.pixelUm, conditions))
        if bleach and self.fatigue is not None:
            cycled = lattice.fatigue_exposure(shape, self.pixelUm, conditions)
            if cycled is not None:
                self.fatigue.expose(*cycled)
            self.fatigue.expose_everywhere(lattice.fatigue_everywhere(conditions))
        np.rint(frame, out=frame)
        np.clip(frame, 0, 65535, out=frame)
        return frame.astype(np.uint16)

    def nextFrames(self, n, shape):
        frames = []
        for _ in range(int(n)):
            with self._lock:
                scanned = self._cursor < len(self._conditions)
                acts = True
                if scanned:
                    conditions = self._conditions[self._cursor]
                    # Its light acts as it is rendered (below), unless it has
                    # already, triggered and lit while the scan ran.
                    acts = self._cursor >= self._lit
                    self._cursor += 1
                    self._lit = max(self._lit, self._cursor)
                    self._rest = FrameConditions(stage_um=conditions.stage_um,
                                                 z_um=conditions.z_um)
                    extra = None
                else:
                    conditions = self._live(self._rest, advance=True, shape=shape)
                    extra = self._liveOffPhotons
            # A frame the camera took: its light acted (a live one too).
            frames.append(self._render(shape, conditions, bleach=acts, extra=extra))
        return frames

    def latestFrame(self, shape, pending: int = 0) -> Optional[np.ndarray]:
        """The newest frame the scan has triggered, as a camera shows its
        latest frame: ``pending`` triggers have come since the frames were
        last taken (:meth:`nextFrames`). Rendered for a look -- it neither
        takes the frame nor lets its light act again; None before any."""
        with self._lock:
            index = min(self._cursor + max(0, int(pending)), len(self._conditions)) - 1
            if index < 0:
                return None
            conditions = self._conditions[index]
        return self._render(shape, conditions)

    def liveFrame(self, shape, advance: bool = False, exposure_s=None) -> np.ndarray:
        """A live frame; ``advance`` lets its light switch the emitters (a
        frame the camera took, not a look at the last one)."""
        with self._lock:
            conditions = self._live(self._rest, exposure_s, advance, shape=shape)
            extra = self._liveOffPhotons
        return self._render(shape, conditions, bleach=advance, extra=extra)

    def _off_light_photons(self, shape, rest: FrameConditions, switching, k_on,
                           k_pattern, exposure_ms, advance, before_ms=0.0):
        """The fluorescence the OFF light excites in a live frame, photons per
        pixel; None when it has none.

        The OFF light is 488 nm like the readout: every emitter it switches
        off fluoresces on the way, as one the readout switches off does (an
        rsEGFP2 gives some 20 photons a cycle, whichever light drives it).
        Over the OFF maxima everything on switches off within the frame --
        a flash -- and then the light keeps cycling what comes back: the
        residual it back-switches itself, and what the ON light switches on.
        So turning the OFF laser on in the live view lights the sample up
        in its striped pattern, with the foci dark at its zeros, as at the
        instrument (in a scan the camera reads only during the readout and
        sees none of it). In readout units: the switch-off events of a
        frame over ``readoutPerMs``, as a readout focus's photons are."""
        lattice = self.lattice
        rows, cols = (int(v) for v in shape)
        width = lattice.detection_sigma_um
        _, _, weights = lattice.view_of(rest)
        view = lattice.sample.view(width, weights)
        # Only where the specimen is (a cell in a much larger chip): the rows
        # and columns its view covers, with the stage, and a margin of blur.
        pixel = self.pixelUm
        if getattr(view, 'wrap', False):
            r0, r1, c0, c1 = 0, rows, 0, cols
        else:
            x0, x1, y0, y1 = view.extent_um
            margin = 4.0 * width
            def span(low, high, stage, n):
                first = int(np.floor((low - margin + stage) / pixel + 0.5 * (n - 1)))
                last = int(np.ceil((high + margin + stage) / pixel + 0.5 * (n - 1))) + 1
                return max(0, first), min(n, last)
            c0, c1 = span(x0, x1, rest.stage_um[0], cols)
            r0, r1 = span(y0, y1, rest.stage_um[1], rows)
        if r1 <= r0 or c1 <= c0:
            return None
        key = (rows, cols, float(pixel), tuple(rest.stage_um), float(rest.z_um), r0, r1, c0, c1)
        if self._liveOffOn is None or self._liveOffKey != key:
            if k_pattern <= 0:
                return None
            # Dark-adapted between the foci: on.
            self._liveOffOn = np.ones((r1 - r0, c1 - c0), dtype=np.float32)
            self._liveOffKey = key
        patternKey = (rows, cols, float(pixel), lattice.off_period, lattice.angle_deg)
        if getattr(self, '_offPatternKey', None) != patternKey:
            self._offPattern = off_pattern(shape, pixel, lattice.off_period, lattice.angle_deg)
            self._offPatternKey = patternKey
        g = self._offPattern[r0:r1, c0:c1]
        residual = lattice.residual
        back = residual / (1.0 - residual) if residual < 1 else 0.0
        b = np.float32(k_pattern) * g               # switching off, /ms
        a = np.float32(k_on) + np.float32(back) * b  # switching back on, /ms
        rate = a + b
        start = self._liveOffOn
        steady = np.where(rate > 0, a / np.maximum(rate, 1e-12), start)
        if before_ms > 0:
            start = steady + (start - steady) * np.exp(-rate * np.float32(before_ms))
        x = rate * np.float32(exposure_ms)
        decay = np.exp(-x)
        mean = np.where(x > 1e-6, steady + (start - steady) * (1.0 - decay)
                        / np.maximum(x, 1e-12), start)
        if advance:
            self._liveOffOn = (steady + (start - steady) * decay).astype(np.float32)
        if k_pattern <= 0 or switching.readout_per_ms <= 0:
            return None
        # A readout focus gives peakCounts x (its emission x ON share) per
        # reference readout, and switches off readoutPerMs x that per ms:
        # photons are switch-off events / readoutPerMs / the reference, ms.
        events = b * mean * np.float32(exposure_ms) / np.float32(switching.readout_per_ms)
        emission = events / np.float32(1e3 * REFERENCE_READOUT_S)
        emission = ndimage.gaussian_filter(emission, width / pixel, mode='nearest')
        # The sample under the detection PSF at each pixel (the stage moves
        # it under the camera-fixed pattern), as photons of a lit sheet.
        x_um = (np.arange(c0, c1) - 0.5 * (cols - 1)) * pixel - rest.stage_um[0]
        y_um = (np.arange(r0, r1) - 0.5 * (rows - 1)) * pixel - rest.stage_um[1]
        density = view.sample(x_um[None, :], y_um[:, None]).astype(np.float32)
        survival = (self.bleaching if self.fatigue is None
                    else _Survival(self.bleaching, self.fatigue))
        if survival is not None:
            xs, ys = np.broadcast_arrays(x_um[None, :], y_um[:, None])
            alive = np.asarray(survival.survival(xs.ravel(), ys.ravel()), dtype=np.float32)
            density *= (alive.reshape(density.shape) if alive.size == density.size
                        else alive.reshape(()))
        reference = math.hypot(lattice.detection_sigma_um, lattice.excitation_sigma_um)
        photons = np.zeros((rows, cols), dtype=np.float64)
        photons[r0:r1, c0:c1] = (lattice.peak_counts * (reference / width) ** 2) * density * emission
        return photons

    def _live(self, rest: FrameConditions, exposure_s=None,
              advance: bool = False, shape=None) -> FrameConditions:
        """The frame at rest: lit by the readout lasers as they are set, and
        with switching, the emitters the light leaves on. With ``shape``, the
        fluorescence the OFF light itself excites is left in
        ``_liveOffPhotons`` (None without OFF light)."""
        self._liveOffPhotons = None
        exposure = float(exposure_s or self.LIVE_EXPOSURE_S)
        light = laser_light({}, self.lattice.excitation, 1, states=self.states)
        if light is None:
            return replace(rest, exposure_s=exposure)
        readout = float(light[0])
        switching = self.lattice.switching_for(self.states)
        if switching is None:
            return replace(rest, readout=readout, exposure_s=exposure)
        exposure_ms = 1e3 * exposure
        on = laser_light({}, switching.on, 1, unswitched_on=False, states=self.states)
        off = laser_light({}, switching.off, 1, unswitched_on=False, states=self.states)
        physics = self.lattice.physics
        emitted = float(physics.emission(readout)) if physics is not None else readout
        k_on = switching.on_per_ms * float(on[0]) if on is not None else 0.0
        k_off = switching.readout_per_ms * emitted
        # The OFF pattern's dose at its maxima grows with its light, and the
        # ON light switches back what it switched off: d(zeta)/dt = k_pattern
        # - k_on zeta, settling at k_pattern / k_on (around a zero the
        # two-state balance k_on / (k_on + k_pattern g) is exp(-zeta g) to
        # first order). The focus itself sits at a zero.
        k_pattern = switching.off_per_ms * float(off[0]) if off is not None else 0.0
        # The lasers are continuous: a frame the camera takes comes after the
        # light of the time since the last one, not of its exposure alone
        # (a 10 ms frame every 100 ms lights the sample all 100 ms).
        before_ms = self._lit_before_ms(exposure_ms) if advance else 0.0

        def zeta_after(zeta, ms):
            if k_on * ms > 1e-9:
                settled = k_pattern / k_on
                return settled + (zeta - settled) * math.exp(-k_on * ms)
            return zeta + k_pattern * ms

        zeta0 = zeta_after(self._liveZeta, before_ms)
        zeta = zeta_after(zeta0, exposure_ms)
        k = k_on + k_off
        start = self._liveOn
        if k * before_ms > 1e-9:
            start = k_on / k + (start - k_on / k) * math.exp(-k * before_ms)
        if k * exposure_ms > 1e-9:
            steady = k_on / k
            decay = math.exp(-k * exposure_ms)
            mean = steady + (start - steady) * (1.0 - decay) / (k * exposure_ms)
            end = steady + (start - steady) * decay
        else:
            mean = end = start
        if advance:
            self._liveOn = end
            self._liveZeta = zeta
        if shape is not None:
            self._liveOffPhotons = self._off_light_photons(
                shape, rest, switching, k_on, k_pattern, exposure_ms, advance, before_ms)
        residual = self.lattice.residual
        lit_ms = exposure_ms + before_ms
        # What the light did all through the frame, for fatigue: the readout
        # switched off (and the ON light back on) what was on at a focus, the
        # ON light dosed it, the OFF light back-switched what it lit.
        return replace(rest, readout=readout, on_fraction=residual + (1.0 - residual) * mean,
                       zeta=0.5 * (zeta0 + zeta), exposure_s=exposure,
                       cycles=k_off * mean * lit_ms, on_dose=k_on * lit_ms,
                       off_dose=k_pattern * lit_ms, continuous=True)

    #: The longest gap between two live frames counted as lit, ms: a live
    #: view stopped for minutes says nothing of the lasers meanwhile, and
    #: switching has long settled after a second.
    MAX_LIT_GAP_MS = 1000.0

    def _lit_before_ms(self, exposure_ms) -> float:
        """How long the lasers lit the sample before this frame's exposure,
        since the last frame taken (0 for the first)."""
        now = self._clock()
        last, self._liveClock = self._liveClock, now
        if last is None:
            return 0.0
        return min(max(0.0, 1e3 * (now - last) - exposure_ms), self.MAX_LIT_GAP_MS)


def off_pattern(shape, pixel_um, period_um, angle_deg) -> np.ndarray:
    """The OFF standing waves' intensity on a ``(rows, cols)`` frame, 1 at
    their maxima: ``(sin^2(pi u / p) + sin^2(pi v / p)) / 2`` in the lattice's
    axes, with its zeros at the foci (:meth:`MockLattice.foci_um`)."""
    rows, cols = (int(v) for v in shape)
    x = (np.arange(cols, dtype=np.float64) - 0.5 * (cols - 1)) * float(pixel_um)
    y = (np.arange(rows, dtype=np.float64) - 0.5 * (rows - 1)) * float(pixel_um)
    angle = math.radians(angle_deg)
    u = x[None, :] * math.cos(angle) + y[:, None] * math.sin(angle)
    v = -x[None, :] * math.sin(angle) + y[:, None] * math.cos(angle)
    k = math.pi / float(period_um)
    return (0.5 * (np.sin(k * u) ** 2 + np.sin(k * v) ** 2)).astype(np.float32)


def _edges(ttl):
    ttl = np.asarray(ttl).astype(bool, copy=False).ravel()
    step = np.diff(ttl.astype(np.int8), prepend=0, append=0)
    return np.flatnonzero(step == 1), np.flatnonzero(step == -1)


def trigger_positions_um(signalDict, detectorName, axes):
    """Stage (x, y) in µm at each rising edge of the detector's scan TTL.

    ``axes`` are the sample's ``(device, µm per volt)``. An axis the scan does
    not drive reads as 0 µm. Returns None when the scan has no TTL for the
    detector (the simulator then triggers once per position; there is nothing
    to place those frames at).
    """
    ttl = ((signalDict or {}).get('TTLCycleSignalsDict') or {}).get(detectorName)
    if ttl is None:
        return None
    rises, _ = _edges(ttl)
    if rises.size == 0:
        return None
    n = np.asarray(ttl).size
    positions = np.zeros((rises.size, 2))
    for column, axis in enumerate(tuple(axes)[:2]):
        signal = axis_um(signalDict, axis, n)
        if signal is not None:
            positions[:, column] = signal[np.clip(rises, 0, signal.size - 1)]
    return positions


def trigger_conditions(signalDict, detectorName, lattice: MockLattice, scan_time_step=None,
                       states: Optional[LaserStates] = None):
    """:class:`FrameConditions` of every frame the detector's scan TTL triggers.

    Frame k is exposed while its TTL is high; what happens between the end
    of frame k-1 and the start of frame k (the ON and OFF pulses) prepares
    it. Each laser's light is its TTL times its power (``states``: what the
    lasers are set to, where the scan has no power waveform for them): the
    ON dose sets the ON fraction, the OFF dose the resolution, the readout
    the signal and how many emitters it switches off while reading -- as
    fast as they emit, so it saturates with them. None when the scan has no
    TTL for the detector.
    """
    positions = trigger_positions_um(signalDict, detectorName, lattice.sample.axes)
    if positions is None:
        return None
    ttl = np.asarray(signalDict['TTLCycleSignalsDict'][detectorName]).ravel()
    n = ttl.size
    rises, falls = _edges(ttl)
    dt_s = float(scan_time_step) if scan_time_step else 1.0 / _DEFAULT_SCAN_RATE_HZ
    dt_ms = 1e3 * dt_s

    z = axis_um(signalDict, lattice.sample.z_axis, n)
    if z is not None:
        z = z[rises] - lattice.sample.focus_um
    readout = laser_light(signalDict, lattice.excitation, n, states=states)
    switching = lattice.switching_for(states)
    on = off = None
    if switching is not None:
        # A switching pulse the scan does not fire did not happen.
        on = laser_light(signalDict, switching.on, n, unswitched_on=False, states=states)
        off = laser_light(signalDict, switching.off, n, unswitched_on=False, states=states)

    conditions = []
    onFraction, zeta = 1.0, 0.0
    previousEnd = 0
    for k, (start, end) in enumerate(zip(rises, falls)):
        if readout is None:
            light, lightS = 1.0, (end - start) * dt_s
        else:
            window = readout[start:end]
            light = float(window.mean()) if window.size else 0.0
            if lattice.physics is not None:
                # Emission (and with it switching and bleaching) saturates.
                window = lattice.physics.emission(window)
            lightS = float(np.sum(window)) * dt_s
        frameOn = 1.0
        offDose = 0.0
        if switching is not None:
            onMs = 0.0
            offFrom = previousEnd
            if on is not None:
                pulse = on[previousEnd:start]
                onMs = float(pulse.sum()) * dt_ms
                lit = np.flatnonzero(pulse)
                if lit.size:
                    offFrom = previousEnd + int(lit[0])
            offMs = float(off[offFrom:start].sum()) * dt_ms if off is not None else 0.0
            offDose = switching.off_per_ms * float(off[previousEnd:start].sum()) * dt_ms \
                if off is not None else 0.0
            cycled = 0.0
            onDose = switching.on_per_ms * onMs
            if onMs > 0:
                before = onFraction
                onFraction = 1.0 - (1.0 - onFraction) * math.exp(-onDose)
                # Without an OFF step only what the readout switched off at
                # the focus is cycled (with one, fatigue_exposure counts the
                # whole ON spot from the dose).
                cycled = onFraction - before
                zeta = switching.off_per_ms * offMs
            else:
                zeta += switching.off_per_ms * offMs
            # Read out while the readout switches the emitters off.
            readMs = lightS * 1e3
            rate = switching.readout_per_ms * readMs
            kept = (1.0 - math.exp(-rate)) / rate if rate > 1e-9 else 1.0
            # The readout switches emitters off down to the residual the
            # switching leaves (back-switching, off-state fluorescence).
            residual = lattice.residual
            frameOn = residual + (onFraction - residual) * kept
            onFraction = residual + (onFraction - residual) * math.exp(-rate)
        conditions.append(FrameConditions(
            stage_um=(float(positions[k, 0]), float(positions[k, 1])),
            z_um=0.0 if z is None else float(z[k]),
            readout=light,
            on_fraction=frameOn,
            zeta=zeta,
            readout_s=lightS,
            cycles=cycled if switching is not None else 0.0,
            on_dose=onDose if switching is not None else 0.0,
            exposure_s=(end - start) * dt_s,
            off_dose=offDose,
        ))
        previousEnd = end
    return conditions


__all__ = ['FrameConditions', 'MockLattice', 'MockLatticeFrames', 'Switching',
           'trigger_conditions', 'trigger_positions_um']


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
