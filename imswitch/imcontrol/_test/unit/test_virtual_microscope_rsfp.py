"""A reversibly switchable fluorescent protein on the MoNaLISA mock camera.

rsEGFP2 (Grotjohann et al., eLife 2012) is a negative switcher: 405 nm
switches it on, the 488 nm light that reads it switches it off again after
some 18 photons, the OFF light leaves a residual (7-8 %), and switching
fatigues it (about 2100 cycles to half). Checked here: the dye's constants
reach the lattice, the residual brings the confocal image back under the
RESOLFT one, cycles fatigue where the ON spots fall, and the live view
switches the sample off under the readout light and back on with 405 nm.
"""
import json
from pathlib import Path

import numpy as np
import pytest

from imswitch.imcontrol.model.virtual_microscope import fluorophores as dyes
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
    assert dye.photons_per_cycle == pytest.approx(0.30 / 0.0165)     # ~18
    assert (dye.switching_residual, dye.fatigue_cycles) == (0.07, 2100.0)


def test_the_dye_sets_the_lattice_switching_and_the_block_can_override_it():
    shipped = json.loads(SETUP.read_text(encoding='utf-8'))
    lattice = MockLattice.from_property(
        shipped['detectors']['Camera']['managerProperties']['mockSample'])
    assert (lattice.residual, lattice.fatigue_cycles) == (0.07, 2100.0)       # omp25: rsEGFP2
    assert (_lattice().residual, _lattice().fatigue_cycles) == (0.0, None)    # generic dye
    named = _lattice(fluorophore='rsEGFP2')
    assert (named.residual, named.fatigue_cycles) == (0.07, 2100.0)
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
    lattice = _lattice(fluorophore='rsEGFP2', fatigueCycles=20)
    conditions = trigger_conditions(_cycle_signals(STEPS, 2), 'Camera', lattice)
    # Every RESOLFT step's ON pulse: 5 e-folds at an ON focus, so what the
    # OFF light switched off is switched back -- cycled -- across the spot.
    assert np.mean([c.on_dose for c in conditions]) == pytest.approx(5.0)
    source = MockLatticeFrames(lattice, 0.075, seed=0)
    x = np.linspace(-4, 4, 400)
    for scan in range(2):
        source.setScan(None, conditions=conditions)
        source.nextFrames(len(conditions), (96, 96))
    left = source.fatigue.survival(x, 0.4 * x)
    # ~18 cycles a point per 12 x 12 scan (144 ON spots of a saturating dose
    # over a lattice cell, 7 % of the emitters never off): two scans are
    # ~1.8 half-lives of 20 cycles.
    assert 0.2 < left.mean() < 0.4
    # Without an OFF step (confocal mode) the foci barely cycle.
    confocal = trigger_conditions(_cycle_signals(STEPS, 0), 'Camera', lattice)
    assert np.mean([c.cycles for c in confocal]) < 0.5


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
