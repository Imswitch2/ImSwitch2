"""The virtual microscope: specimens, fluorophores, PSFs, STED and point scans.

Physics checks against published numbers: the Gaussian PSF widths of Zhang et
al. (2007), pySTED's confocal and STED resolution (Bilodeau et al. 2024), the
apparent filament widths of the shipped samples' own reference renderings.
"""
import json
import math

import numpy as np
import pytest
from PIL import Image

from imswitch.imcontrol.model.virtual_microscope import fluorophores as dyes
from imswitch.imcontrol.model.virtual_microscope import images, psf
from imswitch.imcontrol.model.virtual_microscope.pointscan import (
    PointScanOptics, PointScanSignal,
)
from imswitch.imcontrol.model.virtual_microscope.presets import PAIR_SEPARATIONS_UM
from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
from imswitch.imcontrol.model.virtual_microscope.sted import (
    StedBleaching, StedOptics,
)

def test_a_manifest_brings_its_own_dye(tmp_path):
    Image.fromarray(np.eye(16, dtype=np.uint8) * 255).save(tmp_path / 'line.png')
    (tmp_path / 'own.json').write_text(json.dumps({
        'pixelSizeUm': 0.05,
        'fluorophores': {'JF646-like': {'like': 'ATTO647N', 'emissionNm': 664,
                                        'quantumYield': 0.54}},
        'channels': [{'file': 'line.png', 'fluorophore': 'JF646-like'}]}))
    specimen = images.load(tmp_path / 'own.json')
    dye = dyes.get(specimen.channels[0].fluorophore)
    assert dye.quantum_yield == 0.54 and dye.sigma_ste_m2 == dyes.get('ATTO647N').sigma_ste_m2


# ── fluorophores and PSFs ──────────────────────────────────────────────────
def test_spectra_decide_which_laser_excites_which_stain():
    af488, atto = dyes.get('AF488'), dyes.get('atto 647n')
    assert af488.excitation_efficiency(488) > 0.9 and af488.excitation_efficiency(640) < 1e-3
    assert atto.excitation_efficiency(640) > 0.9 and atto.excitation_efficiency(488) < 1e-3
    assert dyes.GENERIC.excitation_efficiency(405) == 1.0
    assert 0.6 < af488.detected_fraction((500, 550)) < 0.9
    assert af488.detected_fraction((650, 720)) < 0.01
    # Depletion at 775 nm in the red tail, weaker than at 750 nm.
    assert 0.3 < atto.sted_cross_section(775) / atto.sted_cross_section(750) < 0.6
    assert dyes.cross_section_m2(150000) == pytest.approx(5.73e-20, rel=0.01)
    with pytest.raises(ValueError, match='known'):
        dyes.get('Unobtainium')


def test_defocus_spreads_widefield_light():
    sigma = psf.geometric_defocus(0.1, np.array([0.0, 1.0, 3.0]), 1.4)
    assert sigma[0] == pytest.approx(0.1) and sigma[1] > 1.0 and sigma[2] > 3 * 0.95


# ── STED ───────────────────────────────────────────────────────────────────
PYSTED = {'depletion': ['775'], 'excitationNm': 635, 'depletionNm': 750,
          'excitationPowerUw': 10, 'depletionPowerMw': 150}


def test_sted_resolution_follows_pysted():
    """pySTED (gym-sted parameters, ATTO 647N): confocal ~220 nm, ~60 nm at
    150 mW; the resolution sharpens monotonically with the STED power."""
    optics = StedOptics.from_property(PYSTED)
    widths = [optics.resolution_nm(p_sted=p) for p in (0.0, 0.05, 0.2, 0.5, 1.0, 2.0)]
    assert 190 < widths[0] < 230
    assert 50 < widths[4] < 70
    assert all(a > b for a, b in zip(widths, widths[1:]))
    # The square-root law: d ~ d0 / sqrt(1 + zeta) (roughly, through the gate).
    assert widths[5] / widths[4] == pytest.approx(1 / math.sqrt(2), abs=0.1)


def test_sted_bleaches_more_than_confocal_and_off_axis():
    optics = StedOptics.from_property(PYSTED)
    dye = optics.dye(None)
    wl = optics.wavelengths(dye)
    _, _, sted, _ = optics._rates(dye, wl, 1.0, 1.0)
    r, _, confocal, _ = optics._rates(dye, wl, 1.0, 0.0)
    area = lambda b: np.trapezoid(b * 2 * np.pi * r, r)    # noqa: E731
    assert area(sted) > 50 * area(confocal)
    # The donut bleaches the excited molecules around the zero, not at it.
    assert sted.max() > 10 * sted[0]
    # ~0.3 e-folds per frame at 10 us over 20 nm pixels: a quarter lost per frame.
    assert 0.1 < area(sted) * 10e-6 / 0.02 ** 2 < 0.6


def _raster(x0, y0, width, height, pixel):
    nx, ny = int(round(width / pixel)), int(round(height / pixel))
    return np.meshgrid(x0 + np.arange(nx) * pixel, y0 + np.arange(ny) * pixel)


def _scan(block, X, Y, power=1.0, bleaching=None):
    sample = MockSample.from_property(block)
    optics = PointScanOptics.from_property(block)
    signals = {'scanSignalsDict': {'X': X.ravel(), 'Y': Y.ravel(),
                                   '775': np.full(X.size, power)},
               'TTLCycleSignalsDict': {}}
    signal = PointScanSignal(sample, optics, signals, 1, 1e5, bleaching)
    signal.prebuild()
    return signal(0, X.size).reshape(X.shape), optics, sample


STED_BLOCK = {'axes': {'X': 1.0, 'Y': 1.0}, 'preset': 'resolution', 'modality': 'sted',
              'excitation': ['640'], 'depletion': {'775': {'fullScaleV': 1.0}},
              'stedBleaching': False}


def test_a_sted_scan_resolves_what_confocal_cannot():
    """Bead pairs of the resolution target 130 nm apart, along x."""
    k = PAIR_SEPARATIONS_UM.index(0.13)
    x = -12.1 + 2.2 * k
    X, Y = _raster(x - 0.2, 14.0, 0.4, 0.02, 0.01)

    def dip(power):
        image, _, _ = _scan(STED_BLOCK, X, Y, power)
        profile = image.mean(axis=0)
        return profile[len(profile) // 2] / profile.max()

    assert dip(0.0) > 0.95
    assert dip(1.0) < 0.8


def test_the_donut_bleaches_what_it_scans():
    block = dict(STED_BLOCK, stedBleaching=True)
    X, Y = _raster(-3.0, -1.0, 1.0, 1.0, 0.02)
    sample = MockSample.from_property(block)
    optics = PointScanOptics.from_property(block)
    bleaching = optics.make_bleaching(sample)
    assert isinstance(bleaching, StedBleaching)
    first, _, _ = _scan(block, X, Y, 1.0, bleaching)
    second, _, _ = _scan(block, X, Y, 1.0, bleaching)
    assert second.mean() < 0.9 * first.mean()
    # Confocal light barely bleaches.
    bleaching = optics.make_bleaching(sample)
    first, _, _ = _scan(block, X, Y, 0.0, bleaching)
    second, _, _ = _scan(block, X, Y, 0.0, bleaching)
    assert second.mean() > 0.97 * first.mean()


def _detector_scan(block, X, Y, per, bleaching=None):
    """A scan read as a detector reads it: ``per`` detector samples per scan
    sample, at 1 MHz."""
    sample = MockSample.from_property(block)
    optics = PointScanOptics.from_property(block)
    signals = {'scanSignalsDict': {'X': X.ravel(), 'Y': Y.ravel(),
                                   '775': np.full(X.size, 1.0)},
               'TTLCycleSignalsDict': {}}
    return PointScanSignal(sample, optics, signals, per, 1e6, bleaching)


def test_the_detector_samples_of_one_scan_sample_see_one_beam_computed_once():
    """A fine STED scan stopped short of its frame at small pixels (the scan
    outran the virtual sample; reported 2026-12-01): each scan sample is now
    computed once for the detector samples that share it."""
    X, Y = _raster(-3.0, -1.0, 0.4, 0.2, 0.02)
    per = 10
    signal = _detector_scan(STED_BLOCK, X, Y, per)
    whole = signal(0, X.size * per)
    assert whole.shape == (X.size * per,)
    assert np.all(whole.reshape(-1, per) == whole.reshape(-1, per)[:, :1])
    # Reads that split a scan sample give the same samples.
    pieces = np.concatenate([signal(start, 7) for start in range(0, X.size * per, 7)])
    np.testing.assert_allclose(pieces[:whole.size], whole)


def test_bleaching_counts_every_detector_sample_once():
    """Bleaching per scan sample weighs it by the detector samples it stands
    for: reading a scan with 10 detector samples per scan sample bleaches as
    reading it with one at ten times the dwell."""
    block = dict(STED_BLOCK, stedBleaching=True)
    X, Y = _raster(-3.0, -1.0, 0.6, 0.6, 0.02)
    sample = MockSample.from_property(block)
    optics = PointScanOptics.from_property(block)
    fine = optics.make_bleaching(sample)
    _detector_scan(block, X, Y, 10, fine)(0, X.size * 10)
    coarse = optics.make_bleaching(sample)
    signals = {'scanSignalsDict': {'X': X.ravel(), 'Y': Y.ravel(),
                                   '775': np.full(X.size, 1.0)},
               'TTLCycleSignalsDict': {}}
    PointScanSignal(sample, optics, signals, 1, 1e5, coarse)(0, X.size)
    np.testing.assert_allclose(fine.exposure_map(), coarse.exposure_map(), rtol=1e-4,
                               atol=1e-6)


def test_a_sted_block_needs_its_lasers_and_a_sted_dye():
    with pytest.raises(ValueError, match='depletion'):
        PointScanOptics.from_property({'axes': {'X': 1}, 'modality': 'sted'})
    with pytest.raises(ValueError, match='STED cross-section'):
        PointScanOptics.from_property({'axes': {'X': 1}, 'modality': 'sted',
                                       'depletion': ['775'], 'fluorophore': 'AF488'})
    with pytest.raises(ValueError, match='modality'):
        PointScanOptics.from_property({'axes': {'X': 1}, 'modality': 'holography'})


# ── point scans of stains ──────────────────────────────────────────────────
class _States:
    """Lasers on at full power, with their wavelengths."""

    def __init__(self, wavelengths):
        self._w = wavelengths

    def get(self, name):
        from imswitch.imcontrol.model.virtual_microscope.illumination import LaserState
        return LaserState(True, 1.0, (0.0, 1.0), self._w.get(name))

    def wavelength(self, name):
        return self._w.get(name)


def test_a_laser_excites_only_the_stain_that_absorbs_it(tmp_path):
    rgb = np.zeros((40, 40, 3), np.uint8)
    rgb[:, :20, 0] = 255           # left half: the red stain
    rgb[:, 20:, 1] = 255           # right half: the green stain
    Image.fromarray(rgb).save(tmp_path / 'halves.png')
    images.write_manifest(tmp_path / 'halves.json', [
        {'file': 'halves.png', 'component': 'red', 'fluorophore': 'ATTO647N'},
        {'file': 'halves.png', 'component': 'green', 'fluorophore': 'AF488'}], 0.05)
    block = {'axes': {'X': 1.0, 'Y': 1.0}, 'image': str(tmp_path / 'halves.json'),
             'excitation': ['488'], 'saturationPower': None, 'scatterBackground': 0}
    sample = MockSample.from_property(block)
    optics = PointScanOptics.from_property(block)
    x = np.array([-0.5, 0.5])
    signals = {'scanSignalsDict': {'X': x, 'Y': np.zeros(2)}, 'TTLCycleSignalsDict': {}}
    left, right = PointScanSignal(sample, optics, signals, 1, 1e5,
                                  states=_States({'488': 488}))(0, 2)
    assert right > 10 * left
    # A detector band that sees only the red stain sees nothing under 488 nm.
    red = PointScanOptics.from_property(dict(block, detectionBandNm=[650, 720]))
    _, right = PointScanSignal(sample, red, signals, 1, 1e5, states=_States({'488': 488}))(0, 2)
    assert right < 0.1


def test_a_confocal_scan_of_planes_is_sectioned():
    block = {'axes': {'X': 1.0, 'Y': 1.0}, 'zAxis': {'Z': 1.0}, 'image': 'omp25'}
    sample = MockSample.from_property(block)
    optics = PointScanOptics.from_property(block)
    X, Y = _raster(-6.0, -6.0, 12.0, 12.0, 0.1)
    frames = []
    for z in (0.0, 2.5):
        signals = {'scanSignalsDict': {'X': X.ravel(), 'Y': Y.ravel(),
                                       'Z': np.full(X.size, z)}}
        frames.append(PointScanSignal(sample, optics, signals, 1, 1e5)(0, X.size))
    assert frames[1].std() < 0.2 * frames[0].std()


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
