"""Fluorophores: their spectra and photophysics.

A specimen channel names its dye; the dye decides which lasers excite it and
how well (:meth:`Fluorophore.excitation_efficiency`), what share of its
emission a detector's band collects (:meth:`Fluorophore.detected_fraction`),
how it is depleted by STED light (``sigma_ste_m2``, ``lifetime_ns``), how it
bleaches (``bleach_k1``, ``bleach_b``, ``bleach_per_excitation``), whether it
switches reversibly (an RSFP for RESOLFT: its switching contrast and fatigue)
and how it blinks (SMLM).

The two kinds of switching are different regimes. A reversibly switchable
fluorescent protein such as rsEGFP2 is switched as an ensemble, many times:
405 nm light switches it on, the 488 nm light that reads it switches it off
again after some 18 photons, and it survives thousands of such cycles; the
MoNaLISA camera (:mod:`.lattice`) models it. An SMLM dye such as Alexa 647
blinks one molecule at a time into a long-lived dark state, a few photon
bursts of thousands of photons before it bleaches; the ``smlm`` camera
modality (:mod:`.camera`) models it.

Spectra are modelled, not tabulated: absorption is an asymmetric Gaussian
around its peak, tailing far to the blue and dropping fast to the red;
emission rises as a narrow Gaussian and falls off exponentially to the red
(the vibronic tail a STED laser depletes in) -- what the overlap of a laser
line or a filter band with a dye needs at the few-percent level. Cross-sections are
from extinction coefficients (sigma = 1000 ln(10) epsilon / N_A).

The STED and bleaching constants of ``ATTO647N`` are pySTED's, fitted to real
acquisitions (Bilodeau et al., Nat. Mach. Intell. 6, 1197 (2024),
doi:10.1038/s42256-024-00903-w; the gym-sted defaults), on the bleaching model
of Oracz et al., Sci. Rep. 7, 11354 (2017). ``EGFP``'s are pySTED's library
defaults. The other values are typical literature values (FPbase, the dye
makers' data sheets) to within some percent; the SMLM blinking of ``AF647``
(in MEA) and ``AF647-BME`` is Table 1 of Dempsey et al., Nat. Methods 8,
1027 (2011).

``generic`` (no spectra) is excited by every laser alike and seen by every
detector: what the virtual sample always was.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields, replace
from typing import Dict, Mapping, Optional, Sequence, Tuple

import numpy as np

#: Avogadro's number, 1/mol.
_AVOGADRO = 6.02214076e23


def cross_section_m2(extinction_per_m_cm: float) -> float:
    """Absorption cross-section, m^2, from a molar extinction coefficient,
    1/(M cm)."""
    return 1000.0 * math.log(10.0) * float(extinction_per_m_cm) / _AVOGADRO * 1e-4


@dataclass(frozen=True)
class Blinking:
    """Single-molecule blinking (SMLM), in time, at the reference readout
    intensity (a readout level of 1).

    A molecule that is on stays on for ``on_time_s`` on average (shorter in
    proportion to more readout light: it is switched off by the light that
    reads it) and gives ``photons_per_event`` detected photons in that time
    whatever the power -- the dye's photon budget per switching event. One
    that is off comes back after ``dark_time_s`` on average,
    ``activation_gain`` times sooner at full activation power; it bleaches
    after ``events`` switching events on average.

    Dempsey et al., Nat. Methods 8, 1027 (2011), Table 1, characterise a
    dye by four numbers measured on single molecules. Their methods used
    647 nm excitation at 0.8 kW/cm2 and acquired frames at 33 Hz:
    detected photons per switching event, the equilibrium on-off duty cycle
    (the share of time a molecule is on, 400-600 s into the movie, without
    activation light), the survival fraction after 400 s and the number of
    switching cycles before it bleaches. The paper tabulates no on-time;
    :meth:`from_dempsey` derives it, and the dark time, from the four.
    """

    on_time_s: float = 0.077
    dark_time_s: float = 153.0
    events: float = 14.0
    photons_per_event: float = 3823.0
    activation_gain: float = 30.0

    @classmethod
    def from_dempsey(cls, photons_per_event: float, duty_cycle: float, survival_400s: float,
                     cycles: float, activation_gain: float = 30.0) -> 'Blinking':
        """From a row of Dempsey et al.'s Table 1.

        A molecule that bleaches with one chance in ``cycles`` per event and
        of which ``survival_400s`` are left after 400 s lives
        ``-400 / ln(survival)`` s on average, so one cycle (on and dark)
        takes that over ``cycles``, and the duty cycle is the on-time's
        share of it. For Alexa 647 in MEA: 2150 s, 153 s a cycle, 77 ms on
        -- about 50 000 detected photons per second while on. These derived
        times are applied at the demo's chosen reference intensity; the
        activation gain is a model parameter, not a Table 1 measurement.
        """
        if not (0 < duty_cycle < 1 and 0 < survival_400s < 1 and cycles > 0):
            raise ValueError('a duty cycle and a survival fraction are between 0 and 1, '
                             'the switching cycles positive')
        period = -400.0 / math.log(float(survival_400s)) / float(cycles)
        on = float(duty_cycle) * period
        return cls(on_time_s=on, dark_time_s=period - on, events=float(cycles),
                   photons_per_event=float(photons_per_event),
                   activation_gain=float(activation_gain))

    def duty_cycle(self, readout: float = 1.0, activation: float = 0.0) -> float:
        """The share of time an unbleached molecule is on at equilibrium, at
        a readout level (1: the reference) and an activation level (0-1)."""
        if readout <= 0:
            return 1.0
        on = self.on_time_s / float(readout)
        dark = self.dark_time_s / (1.0 + self.activation_gain * float(activation))
        return on / (on + dark)


#: Alexa Fluor 647's rows of Table 1 of Dempsey et al. (2011), by thiol:
#: (detected photons per switching event, equilibrium on-off duty cycle,
#: survival fraction after 400 s, switching cycles).
AF647_DEMPSEY_2011 = {
    'MEA': (3823.0, 0.0005, 0.83, 14.0),
    'BME': (5202.0, 0.0012, 0.73, 26.0),
}


def _af647_blinking(thiol: str) -> Blinking:
    return Blinking.from_dempsey(*AF647_DEMPSEY_2011[thiol])


#: Planck constant (J s) and speed of light (m/s).
_H = 6.62607015e-34
_C = 299792458.0


@dataclass(frozen=True)
class RsfpStates:
    """A reversibly switchable protein's switching photophysics, as SMIS
    models it (D. Bourgeois, "Single molecule imaging simulations with
    advanced fluorophore photophysics", Commun. Biol. 6, 53 (2023); the
    rsEGFP2 parameters of its library, GPL-3.0, after Woodhouse et al., Nat.
    Commun. 11, 741 (2020) and Adam et al., ChemPhysChem 23, e202200192
    (2022)).

    States: *on* (the fluorescent anionic cis chromophore, in fast pH
    exchange with a protonated cis form), *off* (protonated trans) and
    *dark* (a second off state), and bleached. The fluorescent state absorbs
    and switches off to *off* or *dark* with yields ``off_qy`` and
    ``dark_qy``; the off states absorb at 405 nm (and a little at 488 nm)
    and switch back on with ``on_qy`` and ``dark_on_qy``; *off* also returns
    thermally. Extinction coefficients (1/(M cm)) at 405 and 488 nm.
    """

    on_extinction: Tuple[float, float] = (8541.0, 60807.0)
    off_extinction: Tuple[float, float] = (25349.0, 65.0)
    dark_extinction: Tuple[float, float] = (25349.0, 765.0)
    off_qy: float = 9.3e-3
    dark_qy: float = 6.5e-3
    on_qy: float = 0.23
    dark_on_qy: float = 0.29
    thermal_on_per_s: float = 1e-3
    bleach_qy: float = 5e-6
    pka: float = 5.9
    ph: float = 7.5

    @property
    def anionic(self) -> float:
        """Share of the on state that is anionic (fluorescent) at ``ph``."""
        return 1.0 - 1.0 / (1.0 + 10.0 ** (self.ph - self.pka))

    @staticmethod
    def _at(pair, wavelength_nm) -> float:
        """Extinction at a wavelength: the two measured values (405, 488 nm),
        log-linear between them, falling off as a 30 nm Gaussian outside."""
        (e405, e488), nm = pair, float(wavelength_nm)
        if nm <= 405.0:
            return e405 * math.exp(-0.5 * ((nm - 405.0) / 30.0) ** 2)
        if nm >= 488.0:
            return e488 * math.exp(-0.5 * ((nm - 488.0) / 30.0) ** 2)
        t = (nm - 405.0) / 83.0
        return math.exp((1 - t) * math.log(max(e405, 1e-9)) + t * math.log(max(e488, 1e-9)))

    def _per_ms(self, extinction, qy, wavelength_nm, intensity_w_cm2) -> float:
        flux = intensity_w_cm2 * wavelength_nm * 1e-9 / (_H * _C)       # photons/(cm^2 s)
        return cross_section_m2(extinction) * 1e4 * qy * flux * 1e-3

    def off_rate(self, wavelength_nm, intensity_w_cm2) -> float:
        """Off-switching of the on state, 1/ms."""
        return self._per_ms(self._at(self.on_extinction, wavelength_nm) * self.anionic,
                            self.off_qy + self.dark_qy, wavelength_nm, intensity_w_cm2)

    def on_rate(self, wavelength_nm, intensity_w_cm2) -> float:
        """On-switching of what is off (the two off states as the off
        switching fills them), 1/ms."""
        share = self.off_qy / (self.off_qy + self.dark_qy)
        return (share * self._per_ms(self._at(self.off_extinction, wavelength_nm), self.on_qy,
                                     wavelength_nm, intensity_w_cm2)
                + (1 - share) * self._per_ms(self._at(self.dark_extinction, wavelength_nm),
                                             self.dark_on_qy, wavelength_nm, intensity_w_cm2))

    def residual(self, wavelength_nm: float = 488.0) -> float:
        """Share left on in the photostationary state under this light alone:
        back-switching of the off states by it (independent of intensity)."""
        on = self._at(self.on_extinction, wavelength_nm) * self.anionic
        toOff = on * self.off_qy / max(self._at(self.off_extinction, wavelength_nm)
                                       * self.on_qy, 1e-30)
        toDark = on * self.dark_qy / max(self._at(self.dark_extinction, wavelength_nm)
                                         * self.dark_on_qy, 1e-30)
        return 1.0 / (1.0 + toOff + toDark)

    def fatigue_cycles(self) -> float:
        """Switching cycles that bleach half: photons absorbed per cycle (to
        switch off, then back on) times the bleaching yield."""
        absorbed = 1.0 / (self.off_qy + self.dark_qy) + 1.0 / self.on_qy
        return math.log(2.0) / (self.bleach_qy * absorbed)


@dataclass(frozen=True)
class Fluorophore:
    """A dye or fluorescent protein (``None`` fields: not modelled)."""

    name: str
    #: Absorption and emission peaks, nm; None: flat (``generic``).
    excitation_nm: Optional[float] = None
    emission_nm: Optional[float] = None
    #: Molar extinction coefficient at the absorption peak, 1/(M cm).
    extinction: float = 80000.0
    quantum_yield: float = 0.8
    lifetime_ns: float = 3.0
    #: Absorption cross-section at the peak, m^2 (default from ``extinction``).
    sigma_abs_m2: Optional[float] = None
    #: Stimulated-emission cross-section at ``sted_reference_nm``, m^2.
    sigma_ste_m2: Optional[float] = None
    sted_reference_nm: Optional[float] = None
    #: Vibrational relaxation of the ground state, ps (pySTED's tau_vib).
    vibrational_ps: float = 1.0
    #: Bleaching rate under STED light, k = k0 I + k1 I^b (I in W/m^2), from
    #: the excited state (Oracz et al. 2017).
    bleach_k0: float = 0.0
    bleach_k1: float = 0.0
    bleach_b: float = 1.0
    #: Probability that an excitation bleaches the molecule (photon budget:
    #: about quantum_yield / bleach_per_excitation photons before it dies).
    bleach_per_excitation: float = 2e-6
    #: Reversibly switchable (RESOLFT): which wavelengths switch it on / off,
    #: and the quantum yields of switching (per absorbed photon).
    switch_on_nm: Optional[float] = None
    switch_off_nm: Optional[float] = None
    switch_on_qy: Optional[float] = None
    switch_off_qy: Optional[float] = None
    #: Signal left after switching off, relative to on: what back-switching
    #: by the OFF light and off-state fluorescence leave (an RSFP's
    #: switching contrast is 1 / this).
    switching_residual: float = 0.0
    #: Switching cycles after which half the molecules are lost (fatigue).
    fatigue_cycles: Optional[float] = None
    #: ON-switching light (405 nm for rsEGFP2) that loses half the molecules
    #: it reaches, in e-folds of ON switching (the dose that would switch on
    #: all but 1/e of what is off), whatever state they are in: beyond the
    #: cycles it drives, the ON light itself fatigues the protein.
    fatigue_on_dose: Optional[float] = None
    #: The switching state model (SMIS), from which switching rates are
    #: computed for calibrated lasers.
    rsfp: Optional[RsfpStates] = None
    blinking: Optional[Blinking] = None
    #: Widths of the modelled spectra, nm: absorption (Gaussian sigma to the
    #: blue, to the red); emission (Gaussian sigma to the blue, decay length
    #: of the exponential tail to the red).
    excitation_width_nm: Tuple[float, float] = (35.0, 14.0)
    emission_width_nm: Tuple[float, float] = (12.0, 30.0)

    # -- spectra --------------------------------------------------------

    @property
    def is_generic(self) -> bool:
        return self.excitation_nm is None

    @property
    def is_switchable(self) -> bool:
        return self.switch_off_nm is not None

    @property
    def photons_per_cycle(self) -> Optional[float]:
        """Photons a molecule emits on average between switching on and being
        switched off by the light that reads it (a negative switcher):
        quantum yield over off-switching yield -- about 18 for rsEGFP2,
        against a dye's 10^5 or more before it bleaches."""
        if not self.switch_off_qy:
            return None
        return self.quantum_yield / self.switch_off_qy

    @property
    def absorption_m2(self) -> float:
        """Absorption cross-section at the absorption peak, m^2."""
        if self.sigma_abs_m2 is not None:
            return float(self.sigma_abs_m2)
        return cross_section_m2(self.extinction)

    def excitation_efficiency(self, wavelength_nm: Optional[float]) -> float:
        """Absorption at this wavelength relative to the peak (1 for the
        generic dye, or a laser of unknown wavelength)."""
        if self.excitation_nm is None or wavelength_nm is None:
            return 1.0
        return float(_band(wavelength_nm, self.excitation_nm, *self.excitation_width_nm))

    def emission(self, wavelength_nm) -> np.ndarray:
        """Emission spectrum at these wavelengths, peak 1."""
        if self.emission_nm is None:
            return np.ones_like(np.asarray(wavelength_nm, dtype=float))
        return _band(np.asarray(wavelength_nm, dtype=float), self.emission_nm,
                     *self.emission_width_nm, red_tail=True)

    def detected_fraction(self, band_nm: Optional[Sequence[float]]) -> float:
        """Share of the emission inside a detection band ``(low, high)`` nm."""
        if band_nm is None or self.emission_nm is None:
            return 1.0
        low, high = (float(v) for v in band_nm)
        grid = np.arange(self.emission_nm - 8 * self.emission_width_nm[0],
                         self.emission_nm + 8 * self.emission_width_nm[1], 0.5)
        spectrum = self.emission(grid)
        inside = (grid >= low) & (grid <= high)
        return float(spectrum[inside].sum() / spectrum.sum())

    def sted_cross_section(self, wavelength_nm: Optional[float]) -> Optional[float]:
        """Stimulated-emission cross-section at this wavelength, m^2: the
        reference value scaled by the emission spectrum there times lambda^4
        (Fuchtbauer-Ladenburg, sigma_e ~ lambda^4 F_lambda)."""
        if self.sigma_ste_m2 is None:
            return None
        if wavelength_nm is None or self.sted_reference_nm is None or self.emission_nm is None:
            return float(self.sigma_ste_m2)
        here = float(self.emission(wavelength_nm))
        there = float(self.emission(self.sted_reference_nm))
        if there <= 0:
            return 0.0
        return float(self.sigma_ste_m2) * here / there \
            * (float(wavelength_nm) / self.sted_reference_nm) ** 4

    def absorption_at(self, wavelength_nm: Optional[float]) -> float:
        """Absorption cross-section at a wavelength, m^2."""
        return self.absorption_m2 * self.excitation_efficiency(wavelength_nm)

    # -- construction ---------------------------------------------------

    @classmethod
    def from_mapping(cls, name: str, value: Mapping) -> 'Fluorophore':
        """A dye described in a manifest: ``{"excitationNm": 650, ...}``
        (camelCase of the fields; ``like`` starts from a library dye)."""
        base = get(value['like']) if value.get('like') else cls(name)
        names = {f.name: f.name for f in fields(cls)}
        camel = {''.join(p.title() if i else p for i, p in enumerate(n.split('_'))): n
                 for n in names}
        kw = {}
        for key, item in value.items():
            if key == 'like':
                continue
            attr = camel.get(key, names.get(key))
            if attr is None or attr == 'name':
                raise ValueError(f'fluorophore {name!r}: no property {key!r}')
            if attr == 'blinking' and isinstance(item, Mapping):
                item = Blinking(**{camel_to_snake(k): float(v) for k, v in item.items()})
            elif attr.endswith('width_nm'):
                item = tuple(float(v) for v in item)
            elif item is not None and attr != 'blinking':
                item = float(item)
            kw[attr] = item
        return replace(base, name=str(name), **kw)


def camel_to_snake(text: str) -> str:
    out = []
    for ch in str(text):
        if ch.isupper():
            out.append('_')
        out.append(ch.lower())
    return ''.join(out).lstrip('_')


def _band(wavelength, peak, blue, red, red_tail=False):
    wavelength = np.asarray(wavelength, dtype=float)
    d = wavelength - peak
    if red_tail:
        return np.where(d < 0, np.exp(-0.5 * (d / blue) ** 2), np.exp(-np.maximum(d, 0) / red))
    width = np.where(d < 0, blue, red)
    return np.exp(-0.5 * (d / width) ** 2)


GENERIC = Fluorophore('generic')

#: The library, by name (case does not matter when looking one up).
LIBRARY: Dict[str, Fluorophore] = {f.name: f for f in (
    GENERIC,
    # DNA-bound DAPI's absorption band is broad: some 15 % of its peak at
    # 405 nm, so a 405 nm laser excites it.
    Fluorophore('DAPI', 358, 461, extinction=27000, quantum_yield=0.58, lifetime_ns=2.8,
                excitation_width_nm=(25, 25), emission_width_nm=(20, 40)),
    Fluorophore('AF488', 499, 520, extinction=71000, quantum_yield=0.92, lifetime_ns=4.1),
    Fluorophore('EGFP', 488, 507, extinction=55900, quantum_yield=0.60, lifetime_ns=2.6,
                # pySTED's library defaults for the STED of a green dye
                sigma_abs_m2=3e-20, sigma_ste_m2=1e-21, sted_reference_nm=575,
                bleach_k1=1.3e-15, bleach_b=1.4, bleach_per_excitation=1e-5),
    # Negative switcher: 488 nm excites it and switches it off, 405 nm on. Its
    # switching is SMIS's state model (RsfpStates, Bourgeois 2023): off-
    # switching yield 1.58 % (Grotjohann et al. 2012: 1.65 %), on 0.23-0.29;
    # 2.5 % left on under 488 nm alone (back-switching of the off states;
    # in cells 7-8 % has been reported, rising with the OFF power) and
    # some 2000 cycles to half (Grotjohann et al. 2012: ~2100, in vitro).
    # In cells the 405 nm dose is what mainly drives its fatigue ("All-optical
    # strategies to minimize photobleaching in reversibly switchable
    # fluorescent proteins", Nat. Commun. 2025), and
    # RESOLFT time-lapses at 80-90 % ON switching end after some 20 frames
    # (Nat. Commun. 2026, "Time-lapse RESOLFT nanoscopy empowered by deep
    # learning"); 900 e-folds of ON light to half puts a MoNaLISA scan at
    # 80-90 % ON switching at about 5 % lost per frame, about half of it
    # from the 405 nm light (docs/virtual-microscope.rst).
    Fluorophore('rsEGFP2', 478, 503, extinction=60807, quantum_yield=0.32, lifetime_ns=2.0,
                switch_on_nm=405, switch_off_nm=488, switch_on_qy=0.23,
                switch_off_qy=RsfpStates().off_qy + RsfpStates().dark_qy,
                switching_residual=round(RsfpStates().residual(488.0), 4),
                fatigue_cycles=round(RsfpStates().fatigue_cycles()), rsfp=RsfpStates(),
                fatigue_on_dose=900.0, bleach_per_excitation=5e-6),
    Fluorophore('AF568', 578, 603, extinction=91300, quantum_yield=0.69, lifetime_ns=3.6),
    Fluorophore('ATTO647N', 646, 664, extinction=150000, quantum_yield=0.65, lifetime_ns=3.5,
                # pySTED / gym-sted, fitted to acquisitions: sigma_abs at 635 nm
                # (the peak value follows from the modelled spectrum). It is an
                # effective value, some 17x below what the nominal extinction
                # gives: the fit absorbs pySTED's power calibration and focus,
                # so STED's powers are on pySTED's scale. k1 and b were fitted
                # with 750 nm depletion; at 775 nm they are extrapolated.
                sigma_abs_m2=3.2e-21 / math.exp(-0.5 * (11 / 35.0) ** 2),
                sigma_ste_m2=3.0e-22, sted_reference_nm=750,
                bleach_k1=2.9e-16, bleach_b=1.66, bleach_per_excitation=1e-6),
    # The dSTORM dye. Blinking in MEA (the usual dSTORM buffer) and, as
    # AF647-BME, in beta-mercaptoethanol: brighter events, more of them, at
    # more than twice the duty cycle (Dempsey et al. 2011, Table 1).
    Fluorophore('AF647', 650, 665, extinction=239000, quantum_yield=0.33, lifetime_ns=1.0,
                blinking=_af647_blinking('MEA')),
    Fluorophore('AF647-BME', 650, 665, extinction=239000, quantum_yield=0.33, lifetime_ns=1.0,
                blinking=_af647_blinking('BME')),
    # Multicolour beads (TetraSpeck-like: four dyes, 360-660 nm): every laser
    # excites them and every detector sees them -- the fiducials a
    # registration between two detection arms uses.
    Fluorophore('TetraSpeck'),
)}

_custom: Dict[str, Fluorophore] = {}


def _key(name) -> str:
    """A dye name as looked up: case, spaces and hyphens do not matter."""
    return str(name).strip().lower().replace(' ', '').replace('-', '')


def register(fluorophore: Fluorophore) -> Fluorophore:
    """Add a dye (a manifest's own) to the lookup."""
    _custom[_key(fluorophore.name)] = fluorophore
    return fluorophore


def get(name: Optional[str]) -> Fluorophore:
    """A dye by name (None: the generic dye)."""
    if name is None:
        return GENERIC
    if isinstance(name, Fluorophore):
        return name
    key = _key(name)
    for table in (_custom, {_key(k): v for k, v in LIBRARY.items()}):
        found = table.get(key)
        if found is not None:
            return found
    aliases = {'alexa488': 'AF488', 'alexafluor488': 'AF488', 'alexa568': 'AF568',
               'alexa647': 'AF647', 'alexafluor647': 'AF647', 'af647mea': 'AF647', 'atto647n': 'ATTO647N',
               'gfp': 'EGFP'}
    if key in aliases:
        return LIBRARY[aliases[key]]
    raise ValueError(f'no fluorophore {name!r}; known: {", ".join(sorted(LIBRARY))}')


__all__ = ['AF647_DEMPSEY_2011', 'Blinking', 'Fluorophore', 'GENERIC', 'LIBRARY', 'RsfpStates', 'cross_section_m2',
           'get', 'register']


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
