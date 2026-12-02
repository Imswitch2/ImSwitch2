"""A reversibly switchable fluorescent protein on the MoNaLISA mock camera.

rsEGFP2 (Grotjohann et al., eLife 2012) is a negative switcher: 405 nm
switches it on, the 488 nm light that reads it switches it off again after
some 20 photons, the OFF light leaves a residual, and switching fatigues it
(about 2000 cycles to half). Its switching is SMIS's state model (Bourgeois,
Commun. Biol. 2023): checked here against the rates and the residual that
model gives, the rates a scan runs with from the demo lasers' calibrations,
the residual bringing the confocal image back under the RESOLFT one, cycles
fatiguing where the ON spots fall, and the live view switching the sample
off under the readout light, back on with 405 nm and narrowing its spots
under the OFF light.
"""
from dataclasses import replace
from types import SimpleNamespace
import json
from pathlib import Path

import numpy as np
import pytest

from imswitch.imcontrol.model.virtual_microscope import fluorophores as dyes
from imswitch.imcontrol.model.virtual_microscope.illumination import LaserStates
from imswitch.imcontrol.model.virtual_microscope.lattice import (
    FrameConditions, MockLattice, MockLatticeFrames, trigger_conditions,
)
from .test_mock_laser_power import FakeLasers
from .test_mock_monalisa_reconstruction import STEPS, _cycle_signals

SETUP = (Path(__file__).resolve().parents[3] / '_data' / 'user_defaults' / 'imcontrol_setups'
         / 'mock' / 'monalisa' / 'simple_monalisa_mock_scan_setup.json')
SWITCHING = {'on': ['405 (ON)'], 'off': ['488 (OFF)']}
LASERS = {'excitation': ['488 (EXC)'], 'switching': SWITCHING}


def _lattice(**extra):
    return MockLattice.from_property({'axes': {'X': 5.0, 'Y': 5.0}, 'latticePeriodUm': 0.72,
                                      **LASERS, **extra})


def test_rsegfp2_carries_its_switching_photophysics():
    dye = dyes.get('rsEGFP2')
    assert dye.is_switchable and not dyes.get('AF647').is_switchable
    assert dye.photons_per_cycle == pytest.approx(0.32 / 0.0158)     # ~20
    model = dye.rsfp
    # SMIS's rsEGFP2: off-switching 1.58 % per absorbed photon (Grotjohann
    # 2012: 1.65 %), so about 9/ms at 1 kW/cm^2 of 488 nm; 405 nm switches
    # it back some five times faster; the 488 nm light alone leaves 2.5 % on
    # (the off states absorb a little at 488 nm and switch back).
    assert model.off_rate(488, 1000) == pytest.approx(8.8, rel=0.03)
    assert model.on_rate(405, 1000) == pytest.approx(50, rel=0.05)
    assert model.residual(488) == pytest.approx(0.025, abs=0.002)
    assert dye.switching_residual == pytest.approx(model.residual(488), abs=1e-4)
    assert 1500 < dye.fatigue_cycles < 2500                          # Grotjohann: ~2100


def test_the_dye_sets_the_lattice_switching_and_the_block_can_override_it():
    shipped = json.loads(SETUP.read_text(encoding='utf-8'))
    lattice = MockLattice.from_property(
        shipped['detectors']['Camera']['managerProperties']['mockSample'])
    rsegfp2 = dyes.get('rsEGFP2')
    expected = (rsegfp2.switching_residual, rsegfp2.fatigue_cycles)
    assert (lattice.residual, lattice.fatigue_cycles) == expected          # omp25: rsEGFP2
    assert (_lattice().residual, _lattice().fatigue_cycles) == (0.0, None)    # generic dye
    named = _lattice(fluorophore='rsEGFP2')
    assert (named.residual, named.fatigue_cycles) == expected
    tuned = _lattice(fluorophore='rsEGFP2', switchingResidual=0.02, fatigueCycles=500)
    assert (tuned.residual, tuned.fatigue_cycles) == (0.02, 500.0)
    # Without switching there is nothing to fatigue.
    plain = MockLattice.from_property({'axes': {'X': 5.0}, 'image': 'omp25'})
    assert (plain.residual, plain.fatigue_cycles) == (0.0, None)
    with pytest.raises(ValueError, match='switchingResidual'):
        _lattice(switchingResidual=1.5)


def test_the_residual_brings_the_confocal_image_back_under_the_resolft_one():
    perfect, leaky = _lattice(), _lattice(switchingResidual=0.1)
    narrow = FrameConditions(zeta=40.0)
    x = np.linspace(-3, 3, 400)
    y = np.full_like(x, 1.3)
    sharp, *_ = perfect.foci(x, y, narrow)
    mixed, *_ = leaky.foci(x, y, narrow)
    wide, *_ = perfect.foci(x, y, FrameConditions())
    background = sharp.min()
    expected = 0.9 * (sharp - background) + 0.1 * (wide - background) + background
    assert mixed == pytest.approx(expected, rel=1e-6, abs=1e-9)
    # Confocal frames (no OFF light) are untouched by the residual.
    same, *_ = leaky.foci(x, y, FrameConditions())
    assert same == pytest.approx(wide)


def test_switching_cycles_fatigue_the_sample_where_the_on_spots_fall():
    # The cycles alone (no fatigue from the ON light itself).
    lattice = _lattice(fluorophore='rsEGFP2', fatigueCycles=20, fatigueOnDose=None)
    conditions = trigger_conditions(_cycle_signals(STEPS, 2), 'Camera', lattice)
    # Every RESOLFT step's ON pulse: 5 e-folds at an ON focus, so what the
    # OFF light switched off is switched back -- cycled -- across the spot.
    assert np.mean([c.on_dose for c in conditions]) == pytest.approx(5.0)
    # Its OFF light back-switches the residual share of what it lights, a
    # cycle each: over the pattern's mean (half its maxima), every point.
    assert np.mean([c.off_dose for c in conditions]) == pytest.approx(10.0)
    r = lattice.residual
    everywhere = sum(lattice.fatigue_everywhere(c) for c in conditions)
    assert everywhere == pytest.approx(len(conditions) * 0.5 * 10.0 * r / (1 - r) / 20)
    source = MockLatticeFrames(lattice, 0.075, seed=0)
    x = np.linspace(-4, 4, 400)
    for scan in range(2):
        source.setScan(None, conditions=conditions)
        source.nextFrames(len(conditions), (96, 96))
    left = source.fatigue.survival(x, 0.4 * x)
    # ~18 cycles a point per 12 x 12 scan from the ON spots (144 ON spots of
    # a saturating dose over a lattice cell, a few % of the emitters never
    # off) and ~19 from back-switching: two scans are ~3.7 half-lives of 20.
    assert 0.05 < left.mean() < 0.12
    # Without an OFF step (confocal mode) the foci barely cycle.
    confocal = trigger_conditions(_cycle_signals(STEPS, 0), 'Camera', lattice)
    assert np.mean([c.cycles for c in confocal]) < 0.5


def test_the_on_light_itself_fatigues_rsegfp2():
    """In cells rsEGFP2's fatigue is driven mainly by the 405 nm dose: the
    same scan with ten times the ON light costs more than its cycles."""
    lattice = _lattice(fluorophore='rsEGFP2')
    assert lattice.fatigue_on_dose == pytest.approx(900.0)          # the dye's
    conditions = trigger_conditions(_cycle_signals(STEPS, 2), 'Camera', lattice)
    centre = np.zeros(1)

    def lost(scale):
        source = MockLatticeFrames(lattice, 0.075, seed=0)
        source.setScan(None, conditions=[replace(c, on_dose=c.on_dose * scale)
                                         for c in conditions])
        source.nextFrames(len(conditions), (96, 96))
        return -np.log2(source.fatigue.survival(centre, centre)[0])

    # The cycles saturate with the dose; the 405 nm light does not.
    assert lost(10.0) > 2.0 * lost(1.0)
    without = _lattice(fluorophore='rsEGFP2', fatigueOnDose=None)
    plain = MockLatticeFrames(without, 0.075, seed=0)
    plain.setScan(None, conditions=conditions)
    plain.nextFrames(len(conditions), (96, 96))
    assert -np.log2(plain.fatigue.survival(centre, centre)[0]) < lost(1.0)


def test_a_scan_nobody_records_still_fatigues_and_bleaches_the_sample():
    """A time-lapse looked at but not recorded did not fatigue the sample:
    its frames were rendered only when taken (reported 2026-12-01). Frames
    the camera was triggered for let their light act when the next scan is
    set -- as much as if they had been taken, to the grid's rounding."""
    lattice = _lattice(fluorophore='rsEGFP2', fatigueCycles=20, bleachHalfLifeS=0.01)
    conditions = trigger_conditions(_cycle_signals(STEPS, 2), 'Camera', lattice)
    shape = (96, 96)
    taken = MockLatticeFrames(lattice, 0.075, seed=0)
    taken.setScan(None, conditions=conditions)
    taken.nextFrames(len(conditions), shape)
    looked = MockLatticeFrames(lattice, 0.075, seed=0)
    looked.setScan(None, conditions=conditions)
    looked.liveFrame(shape)                          # the camera's size, as shown
    looked.triggered(len(conditions))
    assert looked.fatigue.survival(np.array([0.0]), np.array([0.0]))[0] == 1.0
    looked.setScan(None, conditions=conditions)      # the next time point
    looked.settle()                                  # (in the background)
    x = np.linspace(-2.5, 2.5, 120)
    y = 0.37 * x
    for part in ('fatigue', 'bleaching'):
        a = getattr(taken, part).survival(x, y)
        b = getattr(looked, part).survival(x, y)
        assert a.mean() < 0.95                       # it did act
        assert np.abs(a - b).max() < 0.05, part
    # The next scan sets again without counting those frames twice.
    before = looked.fatigue.survival(x, y)
    looked.setScan(None, conditions=conditions)
    looked.settle()
    np.testing.assert_allclose(looked.fatigue.survival(x, y), before)


def test_a_scan_dims_while_it_runs_and_each_frame_lights_once():
    """The light of the frames a scan triggers acts as the scan runs (it
    acted only when the next scan was set, so a scan looked at did not dim;
    reported 2026-12-02), and a frame lit so, then taken by a recording,
    does not light again."""
    lattice = _lattice(fluorophore='rsEGFP2', fatigueCycles=20)
    conditions = trigger_conditions(_cycle_signals(STEPS, 2), 'Camera', lattice)
    shape = (96, 96)
    x = np.linspace(-2.5, 2.5, 120)
    y = 0.37 * x

    def left(source):
        source.settle()
        return source.fatigue.survival(x, y).mean()

    looked = MockLatticeFrames(lattice, 0.075, seed=0)
    looked.setScan(None, conditions=conditions)
    looked.liveFrame(shape)                          # the camera's size, as shown
    half = len(conditions) // 2
    for _ in range(half):
        looked.triggered(1)
    middle = left(looked)
    assert middle < 0.97                              # dimmer, mid-scan
    for _ in range(len(conditions) - half):
        looked.triggered(1)
    looked.setScan(None, conditions=conditions)      # the rest, at the next scan
    assert left(looked) < middle

    taken = MockLatticeFrames(lattice, 0.075, seed=0)
    taken.setScan(None, conditions=conditions)
    taken.nextFrames(len(conditions), shape)
    mixed = MockLatticeFrames(lattice, 0.075, seed=0)
    mixed.setScan(None, conditions=conditions)
    mixed.liveFrame(shape)
    mixed.triggered(len(conditions))                 # all triggered, lit in the background
    mixed.settle()
    mixed.nextFrames(len(conditions), shape)          # then recorded: no light again
    assert abs(left(mixed) - left(taken)) < 0.05


def test_the_live_view_switches_off_under_the_readout_and_back_on_with_405():
    lattice = _lattice(fluorophore='rsEGFP2')
    lasers = FakeLasers(**{'488 (EXC)': 1.0, '405 (ON)': 0.0, '488 (OFF)': 0.0})
    source = MockLatticeFrames(lattice, 0.075, seed=0, states=lasers.states())
    shape = (64, 64)

    def level(advance):
        conditions = source._live(FrameConditions(), 0.005, advance)
        return conditions.on_fraction

    first = level(False)
    assert level(False) == first                       # a look does not switch
    seen = [level(True) for _ in range(12)]
    assert all(a > b for a, b in zip(seen, seen[1:]))   # it fades under 488
    assert seen[-1] == pytest.approx(lattice.residual, abs=0.02)   # to the residual
    lasers.levels['405 (ON)']['value'] = 5.0           # the ON laser balances it
    recovered = [level(True) for _ in range(12)]
    assert recovered[-1] > 0.8
    assert source.liveFrame(shape, advance=True, exposure_s=0.005).dtype == np.uint16


def _demo_lasers(**fractions):
    """The MoNaLISA demo's lasers, set to ``fractions`` of their range, with
    their simulated calibrations (``calibrationId``) and wavelengths."""
    ids = {'405 (ON)': ('sim-405on-monalisa-demo', 405), '488 (OFF)': ('sim-488off-monalisa-demo', 488),
           '488 (EXC)': ('sim-488exc-monalisa-demo', 488)}
    lasers = FakeLasers(**fractions)
    managers = {name: SimpleNamespace(isBinary=False, valueRangeMin=0.0, valueRangeMax=5.0,
                                      usesCalibrationLookup=lambda: False, wavelength=nm,
                                      getProperty=lambda key, cid=cid: cid)
                for name, (cid, nm) in ids.items()}
    return lasers, LaserStates(lasers, managers)


def test_calibrated_lasers_switch_at_the_rates_of_the_dyes_model():
    """The demo's lasers are calibrated as strong lasers are (2, 5 and 2.4
    kW/cm^2 over a 40 um field at full range): the model gives the rates a
    scan runs with, and at the published rsEGFP2 MoNaLISA settings -- ON at
    30 %, OFF at 15 %, readout at 10 % -- the protocol's pulses match the
    dye: 1 ms ON switches 80-90 % on (the ON laser's efficiency, 0.07: at
    the published intensity the purified protein's photophysics would
    switch everything on 15 times over), 2 ms OFF is ~12 e-folds, a 1 ms
    readout reads ~88 % of what is on. At full power the readout switches
    off within 0.05 ms."""
    shipped = json.loads(SETUP.read_text(encoding='utf-8'))
    lattice = MockLattice.from_property(
        shipped['detectors']['Camera']['managerProperties']['mockSample'])
    _, states = _demo_lasers(**{'405 (ON)': 1.0, '488 (OFF)': 1.0, '488 (EXC)': 1.0})
    switching = lattice.switching_for(states)
    model = dyes.get('rsEGFP2').rsfp
    assert switching.on_per_ms == pytest.approx(model.on_rate(405, 2000), rel=1e-3)
    assert switching.off_per_ms == pytest.approx(model.off_rate(488, 5000), rel=1e-3)
    assert switching.readout_per_ms == pytest.approx(model.off_rate(488, 2400), rel=1e-3)
    efficiency = lattice.switching.on[0].efficiency
    assert efficiency == pytest.approx(0.07)
    assert 0.8 < 1 - np.exp(-0.3 * efficiency * switching.on_per_ms) < 0.9   # 1 ms ON
    assert 10 < 2 * 0.15 * switching.off_per_ms < 14            # 2 ms OFF
    assert 0.85 < 1 - np.exp(-0.1 * switching.readout_per_ms) < 0.92
    assert switching.readout_per_ms > 20                        # full power
    assert 'SMIS' in lattice.describe_switching(states)
    # A rate the block sets is kept; without calibrations, the block's rates.
    tuned = MockLattice.from_property({
        **shipped['detectors']['Camera']['managerProperties']['mockSample'],
        'switching': {**SWITCHING, 'offPerMs': 3.0}})
    assert tuned.switching_for(states).off_per_ms == 3.0
    assert tuned.switching_for(states).on_per_ms == pytest.approx(switching.on_per_ms)
    assert lattice.switching_for(FakeLasers(**{'405 (ON)': 1.0}).states()) == lattice.switching
    assert _lattice().switching_for(states) == _lattice().switching          # no model


def test_the_demo_at_the_published_settings_is_as_dim_and_as_fragile_as_a_monalisa():
    """At the published settings an 18 x 18 scan (40 nm steps) of the demo
    switches 80-90 % on, collects some 100-300 photoelectrons at a bright
    focus (rsEGFP2: ~3.6 detected photons per molecule; a peak pixel of tens
    of electrons over a few of background, in counts of a camera of 0.46
    e-/count) and loses ~5 % of the sample per frame -- RESOLFT time-lapses
    end after some 20 frames. It looked like 60000-count spots that hardly
    bleached (reported 2026-12-01)."""
    block = json.loads(SETUP.read_text(encoding='utf-8'))[
        'detectors']['Camera']['managerProperties']['mockSample']
    lattice = MockLattice.from_property(block)
    assert lattice.electrons_per_count == pytest.approx(0.46)
    _, states = _demo_lasers(**{'405 (ON)': 0.3, '488 (OFF)': 0.15, '488 (EXC)': 0.1})
    steps = 18
    conditions = trigger_conditions(_cycle_signals(steps, 2), 'Camera', lattice,
                                    1.0 / 100_000, states=states)
    assert len(conditions) == steps * steps
    frame = conditions[len(conditions) // 2]
    assert 0.8 < 1 - np.exp(-frame.on_dose) < 0.9

    shape, pixel = (320, 320), 0.075
    photons = lattice.expected_photons(shape, pixel, frame)
    background = lattice.background_photons(pixel, frame)
    assert 15 < photons.max() < 60 and 2 < background < 12        # electrons per pixel
    counts = lattice.expected_counts(shape, pixel, conditions=frame)
    assert counts.max() == pytest.approx(photons.max() / 0.46 + lattice.offset_counts)

    source = MockLatticeFrames(lattice, pixel, seed=0)
    source.liveFrame(shape)                     # the camera's size
    for _ in range(4):
        source.setScan(None, conditions=conditions)
        source.triggered(len(conditions))
    source.setScan(None, conditions=conditions)
    source.settle()
    x, y = np.meshgrid(np.linspace(-5, 5, 41), np.linspace(-5, 5, 41))
    left = source.fatigue.survival(x.ravel(), y.ravel()).mean()
    per_frame = 1 - left ** 0.25
    assert 0.03 < per_frame < 0.08


def test_the_off_light_narrows_the_live_spots_and_the_on_light_holds_them_back():
    shipped = json.loads(SETUP.read_text(encoding='utf-8'))
    lattice = MockLattice.from_property(
        shipped['detectors']['Camera']['managerProperties']['mockSample'])
    lasers, states = _demo_lasers(**{'488 (EXC)': 0.2, '405 (ON)': 0.0, '488 (OFF)': 0.0})
    source = MockLatticeFrames(lattice, 0.075, seed=0, states=states)

    def frame():
        return source._live(FrameConditions(), 0.002, True)

    assert frame().zeta == 0.0
    lasers.levels['488 (OFF)']['value'] = 5.0           # OFF on: the spots narrow
    zetas = [frame().zeta for _ in range(4)]
    assert all(b > a for a, b in zip(zetas, zetas[1:])) and zetas[-1] > 20
    narrow, _ = lattice.effective_sigma_um(FrameConditions(zeta=zetas[-1]))
    wide, _ = lattice.effective_sigma_um(FrameConditions())
    assert narrow < 0.5 * wide
    lasers.levels['405 (ON)']['value'] = 5.0            # ON as well: it settles
    for _ in range(20):
        last = frame()
    switching = lattice.switching_for(states)
    # At the ON laser's rate as it acts (its efficiency, 0.07).
    settled = switching.off_per_ms / (switching.on_per_ms * switching.on[0].efficiency)
    assert last.zeta == pytest.approx(settled, rel=0.05)
    lasers.levels['488 (OFF)']['value'] = 0.0           # OFF off: ON undoes it
    for _ in range(10):
        last = frame()
    assert last.zeta < 0.01


def test_a_dye_without_switching_does_not_switch_in_the_live_view():
    lattice = MockLattice.from_property({'axes': {'X': 5.0}, 'excitation': ['488 (EXC)']})
    lasers = FakeLasers(**{'488 (EXC)': 1.0})
    source = MockLatticeFrames(lattice, 0.075, seed=0, states=lasers.states())
    levels = [source._live(FrameConditions(), 0.01, True).on_fraction for _ in range(5)]
    assert levels == [1.0] * 5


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
