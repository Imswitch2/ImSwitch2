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
from imswitch.imcontrol.model.virtual_microscope import geometry, images, psf
from imswitch.imcontrol.model.virtual_microscope.pointscan import (
    PointScanOptics, PointScanSignal,
)
from imswitch.imcontrol.model.virtual_microscope.presets import PAIR_SEPARATIONS_UM
from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
from imswitch.imcontrol.model.virtual_microscope.specimen import (
    FWHM_PER_SIGMA, Specimen, View,
)
from imswitch.imcontrol.model.virtual_microscope.sted import (
    StedBleaching, StedOptics, gated_fraction,
)

SHIPPED = ('vimentin', 'tubulin', 'omp25')


# ── specimens ──────────────────────────────────────────────────────────────
def test_the_shipped_samples_are_offered_with_their_sources():
    offered = {info.name: info for info in images.available()}
    for name in SHIPPED:
        assert offered[name].shipped
        assert offered[name].description and 'doi' in offered[name].source.lower()


@pytest.mark.parametrize('name, stain', [('vimentin', 'vimentin'), ('tubulin', 'tubulin')])
def test_a_filament_sample_has_its_compartments_and_peaks_at_one(name, stain):
    specimen = images.load(images.resolve(name))
    assert specimen.texel_um == pytest.approx(0.02)
    assert specimen.shape == (1760, 2220)            # the reference rendering's field
    assert specimen.channels[0].fluorophore == 'ATTO647N'
    assert specimen.view(0.1).values.max() == pytest.approx(1.0, rel=1e-3)
    labels, names = specimen.labels()
    assert names[:3] == ('none', 'cytoplasm', 'nucleus') and names[-1] == stain
    # The nucleus is free of filaments, the cytoplasm is not.
    density = specimen.density()
    nucleus, cytoplasm = labels == 2, labels == 1
    assert density[nucleus].mean() < 0.02 * density[labels == 3].mean()
    assert (labels == 3).any() and cytoplasm.any()


def test_the_mitochondria_are_in_planes_around_focus():
    specimen = images.load(images.resolve('omp25'))
    heights = [c.z_um for c in specimen.channels]
    assert len(heights) > 3 and min(heights) < 0 < max(heights)
    assert all(c.fluorophore == 'rsEGFP2' for c in specimen.channels)
    # Most label sits near focus, as the tube axes do.
    mass = [float(c.density.sum()) for c in specimen.channels]
    assert np.argmax(mass) == heights.index(0.0)
    # A focus picks its own planes.
    near = specimen.axial_weights(0.0, 0.412)
    far = specimen.axial_weights(0.75, 0.412)
    assert near[heights.index(0.0)] == 1.0 and far[heights.index(0.0)] < 0.1


@pytest.mark.parametrize('name, fwhm_nm, quartiles', [
    ('vimentin', 82, (84.7, 91.0)), ('tubulin', 55, (69.0, 75.2))])
def test_filament_widths_match_the_reference_rendering(name, fwhm_nm, quartiles):
    """Labelled as their generator labelled them and blurred by the same
    Gaussian, isolated filaments have the apparent width it measured."""
    specimen = images.load(images.resolve(name))
    view = specimen.view(fwhm_nm * 1e-3 / FWHM_PER_SIGMA)
    paths = geometry.read_paths(images.search_folders()[-1] / name / 'centerlines.npz')
    x0, _, y0, _ = specimen.extent_um
    origin = np.array([x0, y0]) - 0.5 * specimen.texel_um     # top-left outer corner
    from scipy.optimize import curve_fit
    from scipy.spatial import cKDTree
    everything = np.concatenate(paths)
    tree = cKDTree(everything)
    owner = np.concatenate([np.full(len(p), k) for k, p in enumerate(paths)])
    rng = np.random.default_rng(0)
    widths = []
    offsets = np.arange(-0.2, 0.2001, 0.01)
    for k in rng.permutation(len(paths)):
        p = paths[k]
        if len(p) < 20:
            continue
        i = len(p) // 2
        t = p[i + 1] - p[i - 1]
        t /= np.linalg.norm(t)
        n = np.array([-t[1], t[0]])
        # Isolated: no other filament within 0.25 µm.
        near = tree.query_ball_point(p[i], 0.25)
        if any(owner[j] != k for j in near):
            continue
        along = np.arange(-0.12, 0.121, 0.02)
        pts = p[i] + along[:, None] * t
        xy = pts[:, None, :] + offsets[None, :, None] * n
        profile = view.sample(xy[..., 0] + origin[0], xy[..., 1] + origin[1]).mean(axis=0)
        try:
            (a, c, s, d), _ = curve_fit(lambda x, a, c, s, d: a * np.exp(-0.5 * ((x - c) / s) ** 2)
                                        + d, offsets, profile, p0=(profile.max(), 0, 0.04, 0))
        except RuntimeError:
            continue
        widths.append(abs(s) * FWHM_PER_SIGMA * 1e3)
        if len(widths) >= 40:
            break
    median = float(np.median(widths))
    assert quartiles[0] - 4 <= median <= quartiles[1] + 4, widths


def test_a_seed_relabels_a_geometry_sample():
    one = MockSample.from_property({'axes': {'X': 1}, 'image': 'omp25', 'seed': 0})
    two = MockSample.from_property({'axes': {'X': 1}, 'image': 'omp25', 'seed': 1})
    assert not np.array_equal(one.density(4), two.density(4))
    assert one.specimen is MockSample.from_property(
        {'axes': {'X': 2}, 'image': 'omp25'}).specimen                  # shared


def test_an_image_specimen_with_a_manifest(tmp_path):
    rgb = np.zeros((64, 80, 3), np.uint8)
    rgb[20:24, 10:70, 0] = 200          # a red line
    rgb[30:50, 40:44, 1] = 255          # a green bar
    Image.fromarray(rgb).save(tmp_path / 'cell.png')
    Image.fromarray((rgb.max(axis=2) > 0).astype(np.uint8)).save(tmp_path / 'mask.png')
    images.write_manifest(tmp_path / 'cell.json', [
        {'file': 'cell.png', 'component': 'red', 'name': 'actin', 'fluorophore': 'AF568'},
        {'file': 'cell.png', 'component': 'green', 'name': 'tubulin', 'brightness': 0.5,
         'fluorophore': 'AF488', 'zUm': 0.4},
    ], 0.05, description='two stains', labels={'file': 'mask.png', 'names': ['none', 'cell']})
    specimen = images.load(images.resolve('cell', folders=[tmp_path]))
    assert specimen.channel_names == ('actin', 'tubulin')
    assert specimen.texel_um == 0.05 and specimen.shape == (64, 80)
    assert [c.z_um for c in specimen.channels] == [0.0, 0.4]
    assert specimen.view(0.1, 'actin').values.max() == pytest.approx(1.0, rel=1e-3)
    assert specimen.view(0.1, 'tubulin').values.max() == pytest.approx(0.5, rel=1e-3)
    # Image row 0 is the smallest y; the array's centre is the origin.
    x0, x1, y0, y1 = specimen.extent_um
    assert (x0 + x1, y0 + y1) == pytest.approx((0.0, 0.0))
    y_line = y0 + 21.5 * 0.05
    assert specimen.brightness(0.0, y_line, channel='actin') > 0.5
    labels, names = specimen.labels()
    assert names[:2] == ('none', 'cell') and set(names[2:]) == {'actin', 'tubulin'}


def test_a_bare_image_and_the_messages_for_a_bad_one(tmp_path):
    Image.fromarray(np.eye(32, dtype=np.uint8) * 255).save(tmp_path / 'diag.png')
    specimen = images.load(tmp_path / 'diag.png', pixel_size_um=0.1)
    assert specimen.texel_um == 0.1 and len(specimen.channels) == 1
    with pytest.raises(ValueError, match='offered'):
        images.resolve('no-such-sample', folders=[tmp_path])
    (tmp_path / 'bad.json').write_text(json.dumps(
        {'channels': [{'file': 'diag.png', 'fluorophore': 'Unobtainium'}]}))
    with pytest.raises(ValueError, match='fluorophore'):
        images.load(tmp_path / 'bad.json')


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


def test_a_tiled_specimen_repeats():
    density = np.zeros((40, 40), np.float32)
    density[10, 10] = 1.0
    specimen = Specimen.from_arrays([density], 0.05, wrap=True, key='tile-test')
    view = specimen.view(0.1)
    x = view.origin_x_um + 10 * 0.05
    y = view.origin_y_um + 10 * 0.05
    assert view.sample(x, y) == pytest.approx(view.sample(x + 2.0, y - 4.0))
    assert view.sample(x, y) > 0.5


def test_a_view_wraps_and_clips_its_lookups():
    view = View(np.arange(9, dtype=np.float32).reshape(3, 3), 1.0, 0.0, 0.0)
    assert view.sample(0.5, 0.5) == pytest.approx(2.0)
    assert view.sample(5.0, 0.0) == 0.0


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


def test_a_manifest_can_describe_its_own_dye():
    dye = dyes.Fluorophore.from_mapping('MyDye', {'like': 'ATTO647N', 'emissionNm': 700,
                                                  'blinking': {'onTimeS': 0.05}})
    assert dye.emission_nm == 700 and dye.sigma_ste_m2 == dyes.get('ATTO647N').sigma_ste_m2
    assert dye.blinking.on_time_s == 0.05


def test_the_focus_and_the_donut():
    r, focus, donut = psf.focus_profiles(0.64, 1.4, 1.518)
    # Circular polarisation at NA 1.4: a little wider than the scalar 0.51 lambda/NA.
    assert 0.51 <= psf.fwhm(r, focus) / (0.64 / 1.4) <= 0.6
    assert donut[0] == 0.0 and 0.15 < r[np.argmax(donut)] < 0.25
    for profile in (focus, donut):
        assert np.trapezoid(profile * 2 * np.pi * r, r) == pytest.approx(1.0, rel=1e-3)
    # Zhang et al.: lateral sigma ~ 0.21 lambda / NA, paraxial below NA 0.7.
    assert psf.widefield_sigma(0.52, 1.4) == pytest.approx(0.21 * 0.52 / 1.4, rel=0.1)
    assert psf.widefield_sigma(0.52, 0.5) == pytest.approx(math.sqrt(2) * 0.52
                                                           / (2 * math.pi * 0.5))
    assert psf.confocal_sigma(0.488, 0.52, 1.4) < psf.widefield_sigma(0.52, 1.4)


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


def test_the_gate_and_the_depletion():
    k = 1 / 3.5e-9
    plain = gated_fraction(0.0, k, 400e-12, 0.75e-9, 8e-9, 25e-9)
    expected = (math.exp(-k * 0.75e-9) - math.exp(-k * 8.75e-9)) / (1 - math.exp(-k * 25e-9))
    assert plain == pytest.approx(expected)
    depleted = gated_fraction(np.array([1.0, 10.0, 100.0]), k, 400e-12, 0.75e-9, 8e-9, 25e-9)
    assert np.all(np.diff(depleted) < 0) and depleted[-1] < 0.01 * plain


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


def test_sted_dims_extended_structure_and_its_background():
    X, Y = _raster(-3.0, -1.0, 2.0, 2.0, 0.05)       # inside the Siemens star
    confocal, _, _ = _scan(STED_BLOCK, X, Y, 0.0)
    sted, _, _ = _scan(STED_BLOCK, X, Y, 1.0)
    assert sted.mean() < 0.5 * confocal.mean()
    X, Y = _raster(24.0, 24.0, 1.0, 1.0, 0.1)        # an empty corner
    emptyConfocal, _, _ = _scan(STED_BLOCK, X, Y, 0.0)
    emptySted, _, _ = _scan(STED_BLOCK, X, Y, 1.0)
    assert emptySted.mean() < 0.5 * emptyConfocal.mean()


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


def test_a_bleaching_block_is_a_fraction_of_the_scans_line():
    from imswitch.imcontrol.model.virtual_microscope.pointscan import _bleach_block
    line = np.r_[np.linspace(0, 1, 400), np.linspace(1, 0, 40)]     # sweep, flyback
    x = np.tile(line, 50)
    y = np.repeat(np.arange(50.0), line.size)
    assert _bleach_block([x, y]) == line.size // 8                 # turns twice a line
    serpentine = np.tile(np.r_[np.linspace(0, 1, 400), np.linspace(1, 0, 400)], 25)
    assert abs(_bleach_block([serpentine, y[:serpentine.size]]) - 100) <= 2  # once a line
    short = np.tile(np.r_[np.linspace(0, 1, 30), np.linspace(1, 0, 4)], 20)
    assert _bleach_block([short, None]) == 16                     # the lower bound
    assert _bleach_block([np.zeros(100), None]) == 256           # no line: the upper


def test_a_sted_scan_says_what_power_and_resolution_its_settings_mean():
    from imswitch.imcontrol.model.virtual_microscope.illumination import LaserState

    class Lasers:
        fractions = {'640': 0.4, '775': 0.6}

        def get(self, name):
            return LaserState(True, self.fractions[name], (0.0, 5.0), self.wavelength(name))

        def wavelength(self, name):
            return float(name)

    block = dict(STED_BLOCK, depletion=['775'], excitation=['640'])
    signals = {'scanSignalsDict': {'X': np.zeros(4), 'Y': np.zeros(4)}}
    signal = PointScanSignal(MockSample.from_property(block), PointScanOptics.from_property(block),
                             signals, 1, 1e5, states=Lasers())
    text = signal.describe()
    assert '640 8 uW (40% of 20 uW, mockSample excitationPowerUw)' in text
    assert '775 210 mW (60% of 350 mW, mockSample depletionPowerMw)' in text
    assert 'effective PSF 72 nm' in text
    confocal = dict(block, modality='confocal')
    assert PointScanSignal(MockSample.from_property(confocal),
                           PointScanOptics.from_property(confocal), signals, 1, 1e5,
                           states=Lasers()).describe() is None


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
