"""Camera modalities: widefield, structured illumination, single-molecule
localisation and light sheet.

A camera images the field around the optical axis; the stage moves the
specimen under it (:class:`.illumination.Stage`, read from what the
positioner controller publishes), so the sample point under a pixel is the
pixel's position minus the stage's. Each stain is excited by the
``excitation`` lasers as they are set (on/off, power, the dye's absorption
at their wavelength), imaged through the detection PSF and read with the
camera's noise (:class:`.detection.CameraNoise`).

* ``widefield`` -- the detection PSF (Zhang et al. 2007, from ``na`` and
  the emission wavelength, or ``psfFwhmUm``) widened by the pixel; a plane
  out of focus is blurred by the cone of light (:func:`.psf.geometric_defocus`)
  but keeps its photons -- widefield has no optical sectioning.
* ``sim`` -- the field lit by a sinusoidal pattern,
  ``1 + m cos(2 pi k.r + phi)``, fixed to the camera, stepping through
  ``simPhases`` phases at each of ``simAngles`` angles, one per frame. The
  image of a pattern times the specimen is computed without an FFT per
  frame: ``V0(r) + m Re(exp(i(k.r + phi)) E_k(r))``, ``E_k`` the specimen
  under the PSF times ``exp(-i k.u)`` (one cached complex view per angle).
* ``smlm`` -- the stain as single molecules (drawn from its density) that
  blink: on, off (``on_time_s``), back (``dark_time_s``, faster with the
  ``activation`` lasers) and bleached after some cycles
  (:class:`.fluorophores.Blinking`; Sage et al., Nat. Methods 16, 387
  (2019); Dempsey et al., Nat. Methods 8, 1027 (2011)). Molecules start on,
  as in dSTORM, and the readout light drives them off. A stain whose dye
  does not blink is taken as restained with the block's ``fluorophore``
  (``AF647``, Alexa 647 in MEA, by default), so any specimen can be the
  sample. An excitation level of 1 is the dye's reference intensity; a
  laser with an ``efficiency`` above 1 reaches beyond it.
* ``lightsheet`` -- a Gaussian sheet (``sheetFwhmUm`` thick at its waist,
  widening along x over its Rayleigh range) lights only the planes near
  focus: out-of-focus planes are dimmed by the sheet, not blurred in.

:class:`VirtualCamera` is the frame source a mock camera draws from;
:func:`render` renders one noise-free frame for a script.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field, replace
from typing import Mapping, Optional, Tuple

import numpy as np

from . import fluorophores as dyes
from .detection import CameraNoise
from .illumination import (
    Laser, LaserStates, PositionerStates, Stage, laser_part, laser_wavelength, parse_lasers,
)
from .photophysics import Bleaching, parse_bleach_half_life
from .psf import aberrated_kernel, diffraction_extent_um, geometric_defocus, widefield_sigma
from .sample import MockSample
from .specimen import BACKGROUND, FWHM_PER_SIGMA, Kernel, Specimen

#: The camera modalities, by ``"modality"``.
CAMERA_MODALITIES = ('widefield', 'sim', 'smlm', 'lightsheet')
#: Frames with an exposure of this many seconds collect ``peakCounts``.
REFERENCE_EXPOSURE_S = 0.1


@dataclass(frozen=True)
class CameraEvents:
    """Transient spots on the camera (``"events"``): a stand-in for the
    activity an event-triggered experiment waits for (a calcium transient, a
    vesicle fusing). About every ``everyFrames`` frames a Gaussian spot
    (``sigmaUm``) lights up at a random place in the field -- fixed on the
    specimen, as the field is when it appears -- as bright as ``brightness``
    times the brightest structure in focus, and fades over
    ``durationFrames`` frames. Lit by the camera's excitation like the
    stains; ``seed`` repeats the same events.
    """

    every_frames: float = 50.0
    sigma_um: float = 0.4
    brightness: float = 1.5
    duration_frames: int = 6
    margin_um: float = 1.0
    seed: int = 0

    @classmethod
    def from_property(cls, value) -> Optional['CameraEvents']:
        if value is None or value is False:
            return None
        if value is True:
            return cls()
        if not isinstance(value, Mapping):
            raise ValueError('mockSample "events" is true or {"everyFrames": ..., "sigmaUm": ..., '
                             '"brightness": ..., "durationFrames": ...}')
        events = cls(
            every_frames=float(value.get('everyFrames', cls.every_frames)),
            sigma_um=float(value.get('sigmaUm', cls.sigma_um)),
            brightness=float(value.get('brightness', cls.brightness)),
            duration_frames=int(value.get('durationFrames', cls.duration_frames)),
            margin_um=float(value.get('marginUm', cls.margin_um)),
            seed=int(value.get('seed', cls.seed)),
        )
        if (events.every_frames < 1 or events.sigma_um <= 0 or events.brightness < 0
                or events.duration_frames < 1 or events.margin_um < 0):
            raise ValueError('mockSample "events": "everyFrames" at least 1, "sigmaUm" '
                             'positive, "durationFrames" at least 1')
        return events

    def level(self, age: int) -> float:
        """Brightness of an event ``age`` frames after it appeared (0 after
        it has faded)."""
        if age < 0 or age >= self.duration_frames:
            return 0.0
        return self.brightness * math.exp(-3.0 * age / self.duration_frames)


@dataclass(frozen=True)
class CameraOptics:
    """The camera side of a ``mockSample`` block.

    ``modality`` (``widefield``, ``sim``, ``smlm``, ``lightsheet``), ``na``
    (1.4), ``refractiveIndex`` (1.518), ``emissionNm`` (the dye's, else
    520), ``psfFwhmUm`` (overrides the PSF from ``na``), ``peakCounts``
    (photons of the brightest structure in focus at full excitation, per
    pixel, in a 100 ms exposure; 2000), ``excitation`` and ``activation``
    lasers, ``illuminationFwhmUm`` (a Gaussian illumination of this width
    centred on the camera; flat when absent), ``scatterBackground``,
    ``bleachHalfLifeS``, ``fluorophore``, ``detectionBandNm``, ``stage``,
    ``focusUm``, the camera's noise (:class:`.detection.CameraNoise`) and
    each modality's own keys (``sim*``, ``smlm*``, ``sheet*``).
    ``fieldRotationDeg`` and ``fieldOffsetUm`` (``[x, y]``) place the field
    on the specimen as a camera mounted with a slight rotation and shift
    sees it (widefield, SIM, light sheet): a camera-to-scan registration
    finds them; ``events`` adds transient spots (:class:`CameraEvents`).
    ``aberrationsNm`` (``{"<Noll index>": <nm RMS>}``) puts a pupil
    aberration in the detection path of a widefield camera; a corrector
    (:meth:`VirtualCamera.set_wavefront_correction`) adds its own phase, and
    what remains blurs the image (:func:`.psf.aberrated_kernel`). Widefield
    only: SIM, light-sheet and SMLM cameras ignore it.
    """

    modality: str = 'widefield'
    na: float = 1.4
    n: float = 1.518
    emission_nm: Optional[float] = None
    psf_fwhm_um: Optional[float] = None
    peak_counts: float = 2000.0
    excitation: Tuple[Laser, ...] = ()
    activation: Tuple[Laser, ...] = ()
    illumination_fwhm_um: Optional[float] = None
    scatter: float = 0.0
    bleach_half_life_s: Optional[float] = None
    fluorophore: Optional[str] = None
    detection_band_nm: Optional[Tuple[float, float]] = None
    stage: Optional[Stage] = None
    focus_um: float = 0.0
    noise: CameraNoise = field(default_factory=CameraNoise)
    sim_period_um: Optional[float] = None
    sim_angles: int = 3
    sim_phases: int = 3
    sim_modulation: float = 0.9
    sim_angle_offset_deg: float = 0.0
    smlm_molecules: int = 200000
    smlm_background: float = 15.0
    sheet_fwhm_um: float = 2.0
    sheet_wavelength_nm: float = 488.0
    field_rotation_deg: float = 0.0
    field_offset_um: Tuple[float, float] = (0.0, 0.0)
    events: Optional[CameraEvents] = None
    aberrations_nm: Tuple[Tuple[int, float], ...] = ()

    @classmethod
    def from_property(cls, value: Mapping, seed=None) -> 'CameraOptics':
        value = value or {}
        modality = str(value.get('modality', 'widefield')).lower()
        if modality not in CAMERA_MODALITIES:
            raise ValueError(f'mockSample "modality" of a camera is one of '
                             f'{", ".join(CAMERA_MODALITIES)}, not {modality!r}')
        keys = {'na': 'na', 'refractiveIndex': 'n', 'emissionNm': 'emission_nm',
                'psfFwhmUm': 'psf_fwhm_um', 'peakCounts': 'peak_counts',
                'illuminationFwhmUm': 'illumination_fwhm_um', 'scatterBackground': 'scatter',
                'focusUm': 'focus_um', 'simPeriodUm': 'sim_period_um',
                'simModulation': 'sim_modulation', 'simAngleOffsetDeg': 'sim_angle_offset_deg',
                'smlmBackground': 'smlm_background', 'sheetFwhmUm': 'sheet_fwhm_um',
                'sheetWavelengthNm': 'sheet_wavelength_nm',
                'fieldRotationDeg': 'field_rotation_deg'}
        kw = {attr: float(value[key]) for key, attr in keys.items() if value.get(key) is not None}
        for key, attr in (('simAngles', 'sim_angles'), ('simPhases', 'sim_phases'),
                          ('smlmMolecules', 'smlm_molecules')):
            if value.get(key) is not None:
                kw[attr] = int(value[key])
        band = value.get('detectionBandNm')
        if band is not None:
            if len(band) != 2 or float(band[0]) >= float(band[1]):
                raise ValueError('mockSample "detectionBandNm" is [<low nm>, <high nm>]')
            kw['detection_band_nm'] = (float(band[0]), float(band[1]))
        if value.get('fluorophore') is not None:
            dyes.get(value['fluorophore'])
            kw['fluorophore'] = str(value['fluorophore'])
        offset = value.get('fieldOffsetUm')
        if offset is not None:
            if len(offset) != 2:
                raise ValueError('mockSample "fieldOffsetUm" is [<x um>, <y um>]')
            kw['field_offset_um'] = (float(offset[0]), float(offset[1]))
        kw['events'] = CameraEvents.from_property(value.get('events'))
        aberrations = value.get('aberrationsNm')
        if aberrations:
            try:
                pairs = tuple(sorted((int(j), float(c)) for j, c in dict(aberrations).items()))
            except (TypeError, ValueError):
                raise ValueError('mockSample "aberrationsNm" is {"<Noll index>": <nm RMS>, ...}')
            if any(j < 1 for j, _ in pairs):
                raise ValueError('mockSample "aberrationsNm": Noll indices start at 1')
            kw['aberrations_nm'] = pairs
        optics = cls(
            modality=modality,
            excitation=parse_lasers(value.get('excitation'), 'excitation'),
            activation=parse_lasers(value.get('activation'), 'activation'),
            bleach_half_life_s=parse_bleach_half_life(value),
            stage=Stage.from_property(value.get('stage')),
            noise=CameraNoise.from_property(value, seed=seed),
            **kw,
        )
        if not 0 < optics.na < optics.n or optics.peak_counts < 0:
            raise ValueError('mockSample "na" must be positive and below "refractiveIndex", '
                             '"peakCounts" not negative')
        if optics.sim_angles < 1 or optics.sim_phases < 1 or not 0 <= optics.sim_modulation <= 1:
            raise ValueError('mockSample "simAngles" and "simPhases" are at least 1, '
                             '"simModulation" 0 to 1')
        if optics.sheet_fwhm_um <= 0 or optics.smlm_molecules < 0:
            raise ValueError('mockSample "sheetFwhmUm" must be positive')
        return optics

    def psf_sigma_um(self, dye: dyes.Fluorophore) -> float:
        """The in-focus detection PSF sigma for this dye, µm."""
        if self.psf_fwhm_um is not None:
            return self.psf_fwhm_um / FWHM_PER_SIGMA
        emission = self.emission_nm or dye.emission_nm or 520.0
        return widefield_sigma(emission * 1e-3, self.na, self.n)


@dataclass(frozen=True)
class FrameState:
    """What a frame sees: where the stage is, the light on each laser, which
    frame of a sequence it is, and for how long it is exposed."""

    stage_um: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    exposure_s: float = REFERENCE_EXPOSURE_S
    index: int = 0
    #: Relative intensity of each excitation / activation laser (None: on).
    excitation: Optional[Tuple[float, ...]] = None
    activation: Optional[Tuple[float, ...]] = None


class VirtualCamera:
    """Frames of a specimen on a camera (the source a mock camera draws from).

    ``frame(shape)`` renders the next frame at the stage position and laser
    settings read now from ``positioners`` and ``lasers`` (read-only views of
    what the controllers publish); ``expected(shape, state)`` renders a
    noise-free frame for any :class:`FrameState`.
    """

    def __init__(self, sample: MockSample, optics: CameraOptics, pixel_um: float,
                 seed=None, lasers: Optional[LaserStates] = None,
                 positioners: Optional[PositionerStates] = None):
        self.sample = sample
        self.optics = optics
        self.pixel_um = float(pixel_um)
        self.lasers = lasers
        self.positioners = positioners
        self._rng = np.random.default_rng(seed)
        self._lock = threading.Lock()
        self._index = 0
        self._bleaching = (Bleaching(optics.bleach_half_life_s)
                           if optics.bleach_half_life_s else None)
        self._molecules = None
        events = optics.events
        self._eventRng = np.random.default_rng(events.seed if events else 0)
        #: (x um, y um, frame it appeared) of the events not yet faded.
        self._events = []
        self._nextEvent = self._eventInterval() if events else None
        #: The phase a corrector adds, ``{noll: nm RMS}``.
        self._correctionNm = {}

    # -- adaptive optics --------------------------------------------------

    def set_wavefront_correction(self, coeffs_nm) -> None:
        """Put this correction on the (virtual) corrector: ``{noll: nm RMS}``."""
        correction = {int(j): float(c) for j, c in dict(coeffs_nm or {}).items()}
        with self._lock:
            self._correctionNm = correction

    def wavefront_correction(self) -> dict:
        with self._lock:
            return dict(self._correctionNm)

    def residual_aberration_nm(self) -> dict:
        """The aberration plus the correction: what the image sees."""
        residual = dict(self.optics.aberrations_nm)
        for j, c in self._correctionNm.items():
            residual[j] = residual.get(j, 0.0) + c
        return {j: c for j, c in residual.items() if abs(c) >= 0.5}

    # -- what the instrument does now -----------------------------------

    def current_state(self, exposure_s: float = REFERENCE_EXPOSURE_S) -> FrameState:
        stage = (PositionerStates().stage_um(None) if self.positioners is None
                 else self.positioners.stage_um(self.optics.stage))

        def light(lasers):
            if not lasers:
                return None
            return tuple(float(laser_part({}, laser, 1, True, self.lasers)[0])
                         for laser in lasers)

        return FrameState(stage_um=stage, exposure_s=float(exposure_s), index=self._index,
                          excitation=light(self.optics.excitation),
                          activation=light(self.optics.activation))

    def frame(self, shape, exposure_s: float = REFERENCE_EXPOSURE_S) -> np.ndarray:
        """The next frame (with noise), as the instrument is set now."""
        with self._lock:
            state = self.current_state(exposure_s)
            photons = self.expected(shape, state, advance=True)
            self._index += 1
            return self.optics.noise.read(photons, self._rng, exposure_s)

    def skip(self, n: int, shape, exposure_s: float = REFERENCE_EXPOSURE_S) -> None:
        """``n`` frames the camera took that nobody read (a free-running
        camera between two looks): its clock moves on -- events appear and
        fade -- and their light bleaches, as if they were taken; nothing is
        rendered. An SMLM camera's molecules wait for the next frame taken."""
        n = int(n)
        if n <= 0:
            return
        with self._lock:
            state = self.current_state(exposure_s)
            cx, cy, sx, sy = self._coordinates(shape, state.stage_um)
            corners = [a[[0, -1]] for a in (cx, cy, sx, sy)]
            X, Y = self._sample_grid(*corners)
            for _ in range(n):
                if self.optics.events is not None:
                    self._advance_events(X, Y, self._index)
                self._index += 1
            if self._bleaching is not None and self.optics.modality != 'smlm':
                self._bleach_field(cx, cy, replace(state, exposure_s=state.exposure_s * n),
                                   self._total_light(state))

    def _total_light(self, state: FrameState) -> float:
        """The strongest excitation any stain sees (what the field emits)."""
        total = 0.0
        for channel in self.sample.specimen.channels:
            dye = dyes.get(channel.fluorophore or self.optics.fluorophore)
            total = max(total, self._stain_light(dye, state.excitation))
        return total

    def look(self, shape, exposure_s: float = REFERENCE_EXPOSURE_S) -> np.ndarray:
        """The frame as it is now (with noise), without taking one: no
        bleaching, no event or blinking moves on."""
        with self._lock:
            state = self.current_state(exposure_s)
            photons = self.expected(shape, state, advance=False)
            return self.optics.noise.read(photons, self._rng, exposure_s)

    # -- rendering ------------------------------------------------------

    def _stain_light(self, dye: dyes.Fluorophore, levels) -> float:
        if levels is None:
            return 1.0
        total = 0.0
        for laser, level in zip(self.optics.excitation, levels):
            total += level * dye.excitation_efficiency(laser_wavelength(laser, self.lasers))
        return total

    def _coordinates(self, shape, stage_um):
        rows, cols = (int(v) for v in shape)
        cx = (np.arange(cols) - 0.5 * (cols - 1)) * self.pixel_um
        cy = (np.arange(rows) - 0.5 * (rows - 1)) * self.pixel_um
        return cx, cy, cx - stage_um[0], cy - stage_um[1]

    def _sample_grid(self, cx, cy, sx, sy):
        """The specimen point (x, y) under every pixel: the field rotated and
        shifted on the specimen as the camera is mounted
        (``fieldRotationDeg``, ``fieldOffsetUm``)."""
        optics = self.optics
        angle = math.radians(optics.field_rotation_deg)
        dx, dy = optics.field_offset_um
        if not angle and not dx and not dy:
            return np.meshgrid(sx, sy)
        stage_x, stage_y = cx[0] - sx[0], cy[0] - sy[0]
        CX, CY = np.meshgrid(cx, cy)
        X = math.cos(angle) * CX - math.sin(angle) * CY + dx - stage_x
        Y = math.sin(angle) * CX + math.cos(angle) * CY + dy - stage_y
        return X, Y

    # -- events ---------------------------------------------------------

    def _eventInterval(self) -> int:
        every = self.optics.events.every_frames
        return max(1, int(round(every * self._eventRng.uniform(0.5, 1.5))))

    def _event_photons(self, X, Y, light: float, advance: bool) -> Optional[np.ndarray]:
        """The events lit in this frame (relative, like a stain's image);
        a frame taken (``advance``) lets new ones appear."""
        events = self.optics.events
        if events is None:
            return None
        index = self._index
        if advance:
            self._advance_events(X, Y, index)
        lit = [(x, y, events.level(index - start)) for x, y, start in self._events]
        lit = [(x, y, level) for x, y, level in lit if level > 0]
        if not lit or light <= 0:
            return None
        out = np.zeros(X.shape)
        s = events.sigma_um
        for x, y, level in lit:
            out += level * np.exp(-0.5 * ((X - x) ** 2 + (Y - y) ** 2) / (s * s))
        return light * out

    def _advance_events(self, X, Y, index: int) -> None:
        """Frame ``index`` is taken: the events due by then appear somewhere
        in the field (``X``, ``Y``: specimen points it covers), those over
        fade."""
        events = self.optics.events
        while self._nextEvent is not None and index >= self._nextEvent:
            margin = events.margin_um
            x0, x1 = float(np.min(X)) + margin, float(np.max(X)) - margin
            y0, y1 = float(np.min(Y)) + margin, float(np.max(Y)) - margin
            if x1 > x0 and y1 > y0:
                self._events.append((self._eventRng.uniform(x0, x1),
                                     self._eventRng.uniform(y0, y1), self._nextEvent))
            self._nextEvent += self._eventInterval()
        self._events = [e for e in self._events if index - e[2] < events.duration_frames]

    def active_events(self):
        """(x um, y um, brightness) of the events lit in the current frame."""
        events = self.optics.events
        if events is None:
            return []
        return [(x, y, events.level(self._index - start)) for x, y, start in self._events
                if events.level(self._index - start) > 0]

    def _illumination(self, cx, cy):
        fwhm = self.optics.illumination_fwhm_um
        if not fwhm:
            return None
        s = fwhm / FWHM_PER_SIGMA
        return (np.exp(-0.5 * (cy / s) ** 2)[:, None] * np.exp(-0.5 * (cx / s) ** 2)[None, :])

    def expected(self, shape, state: FrameState = FrameState(), advance: bool = False):
        """Mean photons per pixel of a frame (no camera noise)."""
        optics = self.optics
        specimen = self.sample.specimen
        cx, cy, sx, sy = self._coordinates(shape, state.stage_um)
        rows, cols = len(cy), len(cx)
        X, Y = (np.meshgrid(sx, sy) if optics.modality == 'smlm'
                else self._sample_grid(cx, cy, sx, sy))
        illumination = self._illumination(cx, cy)
        scale = optics.peak_counts * state.exposure_s / REFERENCE_EXPOSURE_S
        if optics.modality == 'smlm':
            photons = self._smlm(specimen, X, Y, state, scale, advance)
        else:
            photons = np.zeros((rows, cols))
            totalLight = 0.0
            for k, channel in enumerate(specimen.channels):
                dye = dyes.get(channel.fluorophore or optics.fluorophore)
                light = self._stain_light(dye, state.excitation)
                weight = dye.detected_fraction(optics.detection_band_nm)
                totalLight = max(totalLight, light)
                if light <= 0 or weight <= 0:
                    continue
                dz = channel.z_um + state.stage_um[2] - optics.focus_um
                image = self._channel(specimen, k, dye, dz, X, Y, cx, state)
                photons += (light * weight) * image
            if self._bleaching is not None:
                photons *= self._bleaching.survival(X, Y)
            events = self._event_photons(
                X, Y, 1.0 if state.excitation is None else totalLight, advance)
            if events is not None:
                photons += events
            background = (BACKGROUND + optics.scatter) * (
                1.0 if state.excitation is None else totalLight)
            photons = scale * (photons + background)
            if advance and self._bleaching is not None:
                self._bleach_field(cx, cy, state, totalLight)
        if illumination is not None:
            photons = photons * illumination
        return photons

    def _bleach_field(self, cx, cy, state: FrameState, totalLight: float) -> None:
        """The whole lit field bleaches, as much as it emits: one dose per
        cell of the bleaching grid inside the field."""
        from .specimen import FIELD_HALF_UM
        cell = self._bleaching.CELL_UM
        stage = state.stage_um

        def centres(c, offset):
            lo = int(np.ceil((c[0] - offset + FIELD_HALF_UM) / cell))
            hi = int(np.floor((c[-1] - offset + FIELD_HALF_UM) / cell))
            return np.arange(lo, hi + 1) * cell - FIELD_HALF_UM

        gx, gy = centres(cx, stage[0]), centres(cy, stage[1])
        if gx.size == 0 or gy.size == 0:
            return
        GX, GY = np.meshgrid(gx, gy)
        light = totalLight if state.excitation is not None else 1.0
        dose = np.full(GX.shape, state.exposure_s * light)
        if self.optics.illumination_fwhm_um:
            s = self.optics.illumination_fwhm_um / FWHM_PER_SIGMA
            dose *= np.exp(-0.5 * (((GX + stage[0]) / s) ** 2 + ((GY + stage[1]) / s) ** 2))
        self._bleaching.expose(GX, GY, dose)

    def _channel(self, specimen: Specimen, k: int, dye, dz: float, X, Y, cx, state):
        """One stain's image, relative (1: the brightest structure in focus)."""
        optics = self.optics
        index = None if len(specimen.channels) == 1 else k
        sigma0 = math.hypot(optics.psf_sigma_um(dye), self.pixel_um / math.sqrt(12.0))
        if optics.modality == 'lightsheet':
            # The sheet: thicker away from its waist (along x), and dimmer
            # off its centre plane; the detection is focused on the sheet.
            w0 = optics.sheet_fwhm_um / 1.1774
            z_r = math.pi * w0 * w0 * optics.n / (optics.sheet_wavelength_nm * 1e-3)
            w = w0 * np.sqrt(1.0 + (cx / z_r) ** 2)
            sheet = (w0 / w) * np.exp(-2.0 * dz * dz / (w * w))
            sigma = float(geometric_defocus(sigma0, dz, optics.na, optics.n))
            view = specimen.view(sigma, index)
            return view.sample(X, Y) * (sigma0 / sigma) ** 2 * sheet[None, :]
        sigma = float(geometric_defocus(sigma0, dz, optics.na, optics.n))
        if optics.modality == 'sim':
            return self._sim(specimen, index, sigma, sigma0, X, Y, state)
        if self.optics.aberrations_nm or self._correctionNm:
            # Once a camera has an aberration or a corrector, every frame
            # goes through the pupil model, corrected or not: switching
            # back to the Gaussian at zero residual would make the image
            # jump by the difference of the two models.
            view = specimen.view(self._aberrated(self.residual_aberration_nm(), dye, sigma), index)
        else:
            view = specimen.view(sigma, index)
        # Peak-normalised view to photons per pixel: a defocused emitter
        # keeps its photons, spread over a wider spot.
        return view.sample(X, Y) * (sigma0 / sigma) ** 2

    def _aberrated(self, residual: dict, dye, sigma: float) -> Kernel:
        """The detection PSF with ``residual`` in the pupil, widened to
        ``sigma`` as the Gaussian path is: by the configured PSF
        (``psfFwhmUm``) beyond the diffraction limit, the pixel and defocus.
        ``sigma`` is taken in steps of 2 % (as the SIM envelope is), so a
        focus sweep reuses views."""
        optics = self.optics
        emission = (optics.emission_nm or dye.emission_nm or 520.0) * 1e-3
        q = round(math.log(sigma / 0.1) / math.log(1.02))
        sigma_q = 0.1 * 1.02 ** q
        diffraction = widefield_sigma(emission, optics.na, optics.n)
        extra = math.sqrt(max(sigma_q * sigma_q - diffraction * diffraction, 0.0))
        coeffs = tuple(sorted((j, round(c)) for j, c in residual.items()))
        extent = 6.0 * sigma_q + diffraction_extent_um(coeffs, emission, optics.na)

        def make(texel):
            return aberrated_kernel(coeffs, emission, optics.na, texel, sigma_q, extra,
                                    extent_um=extent)

        return Kernel(key=('aberrated', coeffs, round(emission, 4), optics.na, optics.n, q),
                      make=make, extent_um=extent)

    # -- SIM ------------------------------------------------------------

    def sim_pattern(self, index: int) -> Tuple[float, float, float]:
        """(angle rad, period µm, phase rad) of frame ``index``."""
        optics = self.optics
        phase = (index % optics.sim_phases) * 2 * math.pi / optics.sim_phases
        angle = ((index // optics.sim_phases) % optics.sim_angles) * math.pi / optics.sim_angles
        angle += math.radians(optics.sim_angle_offset_deg)
        period = optics.sim_period_um
        if period is None:
            wavelength = next((laser_wavelength(laser, self.lasers)
                               for laser in optics.excitation
                               if laser_wavelength(laser, self.lasers)), None) or 488.0
            period = 1.15 * wavelength * 1e-3 / (2 * optics.na)
        return angle, float(period), phase

    def _sim(self, specimen, index, sigma, sigma0, X, Y, state):
        angle, period, phase = self.sim_pattern(state.index)
        kx = 2 * math.pi / period * math.cos(angle)
        ky = 2 * math.pi / period * math.sin(angle)
        plain = specimen.view(sigma, index).sample(X, Y)
        q = round(math.log(sigma / 0.1) / math.log(1.02))

        def make(texel):
            half = max(1, int(math.ceil(4 * sigma / texel)))
            d = np.arange(-half, half + 1) * texel
            ux, uy = d[None, :], d[:, None]
            g = np.exp(-0.5 * (ux * ux + uy * uy) / (sigma * sigma))
            return g * np.exp(-1j * (kx * ux + ky * uy))

        envelope = specimen.view(Kernel(key=('sim', round(kx, 4), round(ky, 4), q), make=make,
                                        extent_um=4 * sigma), index)
        # The pattern is fixed to the camera: in sample coordinates it moves
        # with the stage.
        stage = state.stage_um
        carrier = np.exp(1j * (kx * (X + stage[0]) + ky * (Y + stage[1]) + phase))
        modulated = np.real(carrier * envelope.sample(X, Y))
        return (plain + self.optics.sim_modulation * modulated) * (sigma0 / sigma) ** 2

    # -- SMLM -----------------------------------------------------------

    def _smlm_molecules(self, specimen: Specimen):
        if self._molecules is None:
            rng = np.random.default_rng(self.sample.seed + 7919)
            xs, ys, which = [], [], []
            total = sum(float(c.density.sum()) for c in specimen.channels) or 1.0
            for k, channel in enumerate(specimen.channels):
                density = channel.density
                n = int(round(self.optics.smlm_molecules * float(density.sum()) / total))
                if n == 0:
                    continue
                flat = density.ravel().astype(np.float64)
                pick = rng.choice(flat.size, size=n, p=flat / flat.sum())
                r, c = np.divmod(pick, density.shape[1])
                xs.append(specimen.origin_um[0] + (c + rng.uniform(-0.5, 0.5, n))
                          * specimen.texel_um)
                ys.append(specimen.origin_um[1] + (r + rng.uniform(-0.5, 0.5, n))
                          * specimen.texel_um)
                which.append(np.full(n, k))
            x = np.concatenate(xs) if xs else np.zeros(0)
            self._molecules = {
                'x': x, 'y': np.concatenate(ys) if ys else np.zeros(0),
                'channel': np.concatenate(which) if which else np.zeros(0, int),
                'state': np.ones(x.size, dtype=np.int8),        # 1 on, 0 off, -1 bleached
            }
        return self._molecules

    def _smlm_dyes(self, specimen: Specimen):
        """The dye each stain blinks as: its own if that blinks, else the
        block's ``fluorophore`` (the sample restained for SMLM), else
        Alexa 647 in MEA."""
        fallback = dyes.get(self.optics.fluorophore or 'AF647')
        if fallback.blinking is None:
            fallback = dyes.get('AF647')
        stains = [dyes.get(c.fluorophore) if c.fluorophore else fallback
                  for c in specimen.channels]
        return [d if d.blinking is not None else fallback for d in stains]

    def smlm_summary(self, readout: float = 1.0, activation: float = 0.0) -> str:
        """What the SMLM camera runs on, for the log."""
        specimen = self.sample.specimen
        mol = self._smlm_molecules(specimen)
        parts = []
        for k, dye in enumerate(self._smlm_dyes(specimen)):
            b = dye.blinking
            n = int((mol['channel'] == k).sum())
            parts.append(
                f'{n} molecules of {dye.name}: {b.photons_per_event:.0f} photons per switching '
                f'event, on for {1e3 * b.on_time_s / max(readout, 1e-9):.0f} ms, duty cycle '
                f'{b.duty_cycle(readout, activation):.2g}, {b.events:.0f} switching cycles')
        return '; '.join(parts)

    def _smlm(self, specimen, X, Y, state, scale, advance):
        optics = self.optics
        mol = self._smlm_molecules(specimen)
        rows, cols = X.shape
        dye_of = self._smlm_dyes(specimen)
        readout = np.array([self._stain_light(d, state.excitation) for d in dye_of])
        # The background is what the readout light makes of the sample and
        # the buffer: none with the lasers off.
        photons = np.full((rows, cols), optics.smlm_background * state.exposure_s
                          / REFERENCE_EXPOSURE_S * float(readout.max(initial=0.0)))
        if mol['x'].size == 0:
            return photons
        activation = 0.0 if state.activation is None else sum(state.activation)
        timeOn = self._smlm_time_on(mol, dye_of, readout, activation, state.exposure_s, advance)
        x0, y0 = X[0, 0], Y[0, 0]
        p = self.pixel_um
        lit = (timeOn > 0) & (mol['x'] >= x0 - 3 * p) & (mol['x'] <= X[0, -1] + 3 * p) \
            & (mol['y'] >= y0 - 3 * p) & (mol['y'] <= Y[-1, 0] + 3 * p)
        if lit.any():
            k = mol['channel'][lit]
            blink = [d.blinking for d in dye_of]
            # Photons arrive at the event's budget over its on-time: a rate
            # in proportion to the light. The mean only -- the camera draws
            # the shot noise.
            rate = (np.array([b.photons_per_event / b.on_time_s for b in blink]) * readout)[k]
            emitted = rate * timeOn[lit]
            sigma = math.hypot(optics.psf_sigma_um(dye_of[0]), p / math.sqrt(12.0))
            photons += splat_gaussians(rows, cols, (mol['x'][lit] - x0) / p,
                                       (mol['y'][lit] - y0) / p, emitted, sigma / p)
        return photons

    def _smlm_time_on(self, mol, dye_of, readout, activation, exposure_s, advance):
        """How long each molecule is on during the frame, s. ``advance``
        draws the frame's switching (an off molecule may come on, an on one
        go off or bleach; one transition each way at most) and keeps the
        states; otherwise the expected on-time of those on now."""
        rng = self._rng
        k = mol['channel']
        blink = [d.blinking for d in dye_of]
        offRate = (readout / np.array([b.on_time_s for b in blink]))[k]          # 1/s
        backRate = np.array([(1.0 + b.activation_gain * activation) / b.dark_time_s
                             for b in blink])[k]
        bleachShare = 1.0 / np.array([b.events for b in blink])[k]
        state = mol['state']
        T = float(exposure_s)
        isOn, isOff = state == 1, state == 0
        if not advance:
            timeOn = np.zeros(state.size)
            rate = np.maximum(offRate[isOn], 1e-12)
            timeOn[isOn] = (1.0 - np.exp(-rate * T)) / rate
            return timeOn
        # Drawn only for the molecules a draw can change: most are dark, and
        # few of those return in a frame.
        timeOn = np.zeros(state.size)
        on = np.flatnonzero(isOn)
        # On at the start: on until it leaves or the frame ends.
        leave = rng.exponential(1.0, on.size) / np.maximum(offRate[on], 1e-12)
        timeOn[on] = np.minimum(T, leave)
        goes = on[leave < T]
        # Off at the start: it may come back during the frame (at a time
        # drawn from the exponential cut at the frame's end), then stay on
        # until it leaves (drawn afresh) or the frame ends.
        off = np.flatnonzero(isOff)
        rate = np.maximum(backRate[off], 1e-12)
        comes = -np.expm1(-rate * T)                     # P(back within the frame)
        picked = rng.random(off.size) < comes
        returns = off[picked]
        back = -np.log1p(-rng.random(returns.size) * comes[picked]) / rate[picked]
        stay = rng.exponential(1.0, returns.size) / np.maximum(offRate[returns], 1e-12)
        timeOn[returns] = np.minimum(T - back, stay)
        leavesAgain = back + stay < T
        state[returns[~leavesAgain]] = 1
        left = np.concatenate([goes, returns[leavesAgain]])
        bleached = rng.random(left.size) < bleachShare[left]
        state[left] = 0
        state[left[bleached]] = -1
        return timeOn


class CameraFrames:
    """A :class:`VirtualCamera` as the frame source of a mock camera that
    takes frames by itself or on triggers (the mock Hamamatsu; the
    interface of :class:`.lattice.MockLatticeFrames`): ``liveFrame`` takes
    (``advance``) or looks at a frame, ``nextFrames`` takes triggered ones
    at the last exposure; the lasers it reads are ``states``.
    ``free_running``: the mock camera takes a frame every frame period
    whether or not it is read, so the live view (which only looks) sees the
    camera's clock move -- its events -- as a real camera's (``skip``)."""

    free_running = True

    def __init__(self, camera: VirtualCamera):
        self.camera = camera
        self._exposure_s = REFERENCE_EXPOSURE_S

    @property
    def states(self):
        return self.camera.lasers

    @states.setter
    def states(self, states):
        self.camera.lasers = states

    @property
    def pixelUm(self) -> float:
        return self.camera.pixel_um

    def liveFrame(self, shape, advance: bool = False, exposure_s=None) -> np.ndarray:
        if exposure_s:
            self._exposure_s = float(exposure_s)
        if advance:
            return self.camera.frame(shape, self._exposure_s)
        return self.camera.look(shape, self._exposure_s)

    def nextFrames(self, n, shape):
        return [self.camera.frame(shape, self._exposure_s) for _ in range(int(n))]

    def skip(self, n, shape) -> None:
        """``n`` frames taken and not read (see :meth:`VirtualCamera.skip`)."""
        self.camera.skip(n, shape, self._exposure_s)

    def latestFrame(self, shape, pending: int = 0):
        return None                     # the camera's own look is the latest

    def setScan(self, positions_um, pixel_um=None, conditions=None) -> None:
        if pixel_um is not None:
            self.camera.pixel_um = float(pixel_um)


def splat_gaussians(rows: int, cols: int, cx, cy, amplitude, sigma_px: float) -> np.ndarray:
    """Gaussian spots (total ``amplitude`` photons each, pixel-integrated
    approximately) at fractional pixel positions ``(cx, cy)``."""
    out = np.zeros(rows * cols)
    if len(cx) == 0:
        return out.reshape(rows, cols)
    r = max(1, int(math.ceil(3 * sigma_px)))
    d = np.arange(-r, r + 1, dtype=np.float64)
    c0 = np.rint(cx).astype(np.int64)
    r0 = np.rint(cy).astype(np.int64)
    gx = np.exp(-0.5 * ((d[None, :] - (cx - c0)[:, None]) / sigma_px) ** 2)
    gy = np.exp(-0.5 * ((d[None, :] - (cy - r0)[:, None]) / sigma_px) ** 2)
    norm = gx.sum(axis=1) * gy.sum(axis=1)
    weights = (np.asarray(amplitude, float) / np.maximum(norm, 1e-12))[:, None, None] \
        * gy[:, :, None] * gx[:, None, :]
    rr = r0[:, None, None] + d.astype(np.int64)[None, :, None]
    cc = c0[:, None, None] + d.astype(np.int64)[None, None, :]
    rr, cc = np.broadcast_arrays(rr, cc)
    ok = (rr >= 0) & (rr < rows) & (cc >= 0) & (cc < cols)
    np.add.at(out, (rr[ok] * cols + cc[ok]), np.broadcast_to(weights, rr.shape)[ok])
    return out.reshape(rows, cols)


def render(sample, *, shape=(512, 512), pixel_um: float = 0.1, modality: str = 'widefield',
           state: FrameState = FrameState(), noise: bool = False, seed=None,
           **options) -> np.ndarray:
    """One frame of a specimen, for a script.

    ``sample`` is a :class:`.sample.MockSample`, a ``mockSample`` block, or a
    preset or virtual-sample name; ``options`` are ``mockSample`` keys
    (``na``, ``excitation``, ``simPeriodUm``, ...).
    """
    if isinstance(sample, str):
        from .specimen import PRESETS
        sample = {'preset': sample} if sample in PRESETS else {'image': sample}
    if isinstance(sample, Mapping):
        sample = MockSample.from_property(dict(sample), require_axes=False)
    optics = CameraOptics.from_property(dict(options, modality=modality), seed=seed)
    camera = VirtualCamera(sample, optics, pixel_um, seed=seed)
    photons = camera.expected(shape, state, advance=modality == 'smlm')
    if not noise:
        return photons
    return optics.noise.read(photons, np.random.default_rng(seed), state.exposure_s)


__all__ = ['CAMERA_MODALITIES', 'CameraEvents', 'CameraFrames', 'CameraOptics', 'FrameState', 'REFERENCE_EXPOSURE_S',
           'VirtualCamera', 'render', 'splat_gaussians']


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
