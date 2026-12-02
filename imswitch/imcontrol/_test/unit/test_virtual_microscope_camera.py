"""The virtual microscope's camera modalities and the mock cameras that use
them: widefield, SIM, SMLM and light sheet; noise; a mock camera that follows
its stage and its lasers; the shipped setups that use them."""
import json
from pathlib import Path

import numpy as np
import pytest

from imswitch.imcontrol.model import DetectorInfo
from imswitch.imcontrol.model.managers.detectors.AVManager import AVManager
from imswitch.imcontrol.model.virtual_microscope.camera import (
    CameraOptics, FrameState, VirtualCamera, render, splat_gaussians,
)
from imswitch.imcontrol.model.virtual_microscope.detection import CameraNoise, dead_time
from imswitch.imcontrol.model.virtual_microscope.illumination import (
    LaserState, PositionerStates, Stage,
)
from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
from imswitch.imcontrol.model.virtual_microscope.specimen import Specimen

SETUPS = Path(__file__).resolve().parents[3] / '_data' / 'user_defaults' / 'imcontrol_setups'


def _camera(block, pixel_um=0.1, seed=0, **kw):
    sample = MockSample.from_property(block, require_axes=False)
    return VirtualCamera(sample, CameraOptics.from_property(block, seed=seed), pixel_um,
                         seed=seed, **kw)


def _shift(a, b):
    """The (rows, cols) shift that best maps a onto b (FFT cross-correlation)."""
    f = np.fft.ifft2(np.fft.fft2(b - b.mean()) * np.conj(np.fft.fft2(a - a.mean()))).real
    r, c = np.unravel_index(np.argmax(f), f.shape)
    return [(v + n // 2) % n - n // 2 for v, n in zip((r, c), f.shape)]


# ── events and the camera's mounting (the etSTED demo) ──────────────────────
def test_events_appear_about_every_n_frames_fade_and_stay_on_the_specimen():
    camera = _camera({'preset': 'beads', 'events': {'everyFrames': 10, 'durationFrames': 3,
                                                    'sigmaUm': 0.4, 'seed': 2}})
    seen = {}
    for index in range(200):
        camera.frame((64, 64), 0.1)
        for x, y, _ in camera.active_events():
            seen.setdefault((x, y), []).append(index)
    assert 10 <= len(seen) <= 30                           # about one in ten frames
    for frames in seen.values():                           # lit for at most 3 frames, then gone
        assert frames == list(range(frames[0], frames[0] + len(frames))) and len(frames) <= 3
    # A look does not let time pass: no new event, none fades.
    before = camera.active_events()
    camera.look((64, 64), 0.1)
    assert camera.active_events() == before
    # The spot is where the event is: brightest at its place on the specimen.
    camera2 = _camera({'preset': 'beads', 'events': {'everyFrames': 1, 'durationFrames': 2,
                                                     'brightness': 50.0, 'seed': 5}})
    for _ in range(3):
        camera2.frame((64, 64), 0.1)
    x, y, _ = camera2.active_events()[-1]
    image = camera2.expected((64, 64), FrameState(), advance=False)
    row, col = np.unravel_index(np.argmax(image), image.shape)
    assert abs((col - 31.5) * 0.1 - x) < 0.2 and abs((row - 31.5) * 0.1 - y) < 0.2
    with pytest.raises(ValueError, match='everyFrames'):
        CameraOptics.from_property({'events': {'everyFrames': 0}})


def test_a_rotated_and_shifted_camera_sees_the_specimen_as_mounted():
    block = {'preset': 'beads', 'psfFwhmUm': 0.25}
    plain = _camera(block).expected((96, 96), FrameState())
    turned = _camera({**block, 'fieldRotationDeg': 90.0}).expected((96, 96), FrameState())
    # 90 degrees: pixel (row, col) sees what the plain camera sees at (col, 95 - row)
    np.testing.assert_allclose(turned, np.rot90(plain, k=1), rtol=0, atol=0.01 * plain.max())
    shifted = _camera({**block, 'fieldOffsetUm': [1.0, -0.5]}).expected((96, 96), FrameState())
    assert _shift(shifted, plain) == [-5, 10]       # the specimen moves the other way
    with pytest.raises(ValueError, match='fieldOffsetUm'):
        CameraOptics.from_property({'fieldOffsetUm': [1.0]})


# ── widefield ──────────────────────────────────────────────────────────────
def test_the_field_follows_the_stage():
    camera = _camera({'preset': 'cells'})
    here = camera.expected((128, 128), FrameState(stage_um=(0.0, 0.0, 0.0)))
    moved = camera.expected((128, 128), FrameState(stage_um=(1.5, -0.8, 0.0)))
    # The sample moves with the stage: +1.5 µm is +15 pixels.
    assert _shift(here, moved) == [-8, 15]


def test_widefield_defocus_spreads_light_but_keeps_it():
    camera = _camera({'preset': 'beads', 'scatterBackground': 0})
    region = FrameState(stage_um=(10.0, -15.0, 0.0))
    focus = camera.expected((200, 200), region)
    blurred = camera.expected((200, 200), FrameState(stage_um=(10.0, -15.0, 1.5)))
    background = 2000 * 0.03                         # peakCounts x autofluorescence
    assert (blurred - background).sum() == pytest.approx((focus - background).sum(), rel=0.1)
    assert blurred.max() < 0.3 * focus.max()


def test_a_light_sheet_dims_what_is_off_the_sheet():
    camera = _camera({'preset': 'beads', 'modality': 'lightsheet', 'sheetFwhmUm': 1.0,
                      'scatterBackground': 0})
    focus = camera.expected((100, 100), FrameState(stage_um=(10.0, -15.0, 0.0)))
    off = camera.expected((100, 100), FrameState(stage_um=(10.0, -15.0, 1.5)))
    background = 2000 * 0.03
    assert (off - background).sum() < 0.05 * (focus - background).sum()


def test_the_lasers_light_the_stains_they_excite():
    camera = _camera({'preset': 'cells', 'fluorophore': 'AF488',
                      'excitation': {'488': {'wavelengthNm': 488}, '640': {'wavelengthNm': 640}}})
    blue = camera.expected((64, 64), FrameState(excitation=(1.0, 0.0)))
    red = camera.expected((64, 64), FrameState(excitation=(0.0, 1.0)))
    dark = camera.expected((64, 64), FrameState(excitation=(0.0, 0.0)))
    assert blue.mean() > 10 * red.mean()
    assert red.max() == pytest.approx(dark.max()) and dark.max() < 1.0


def test_the_illumination_can_fall_off_towards_the_edge():
    flat = _camera({'preset': 'resolution'}).expected((100, 100))
    spot = _camera({'preset': 'resolution', 'illuminationFwhmUm': 4.0}).expected((100, 100))
    assert spot[50, 50] / flat[50, 50] == pytest.approx(1.0, rel=0.05)
    assert spot[50, 0] < 0.1 * flat[50, 0]


def test_widefield_bleaches_where_it_lights():
    camera = _camera({'preset': 'cells', 'bleachHalfLifeS': 0.5})
    first = camera.expected((64, 64), FrameState(exposure_s=0.5), advance=True)
    second = camera.expected((64, 64), FrameState(exposure_s=0.5))
    background = 2000 * 5 * 0.03
    assert (second - background).sum() == pytest.approx(0.5 * (first - background).sum(),
                                                        rel=0.05)


# ── SIM ────────────────────────────────────────────────────────────────────
def test_skipped_frames_move_the_events_as_taken_ones():
    """Frames a free-running camera takes but nobody reads move its clock as
    taken ones do: the same events, at the same frames."""
    block = {'preset': 'beads', 'events': {'everyFrames': 10, 'durationFrames': 3, 'seed': 2}}
    taken, skipped = _camera(block), _camera(block)
    for _ in range(57):
        taken.frame((64, 64), 0.1)
    skipped.skip(57, (64, 64), 0.1)
    assert skipped._index == taken._index == 57
    assert skipped.active_events() == taken.active_events()


def test_a_free_running_mock_camera_shows_its_events_live():
    """The live view only looks at the camera; a free-running camera takes
    a frame every frame period whether or not it is read, so its events --
    which come with frames -- show. They never did in the etSTED demo
    (reported 2026-12-02). A recording then reads the frames a look took
    without taking them again."""
    import time
    from imswitch.imcontrol.model.interfaces.hamamatsu_mock import MockHamamatsu
    from imswitch.imcontrol.model.virtual_microscope.camera import CameraFrames
    camera = MockHamamatsu()
    camera.setPropertyValue('subarray_hsize', 64)
    camera.setPropertyValue('subarray_vsize', 64)
    camera.setPropertyValue('internal_frame_rate', 100)
    source = CameraFrames(_camera({'preset': 'beads', 'events': {
        'everyFrames': 10, 'durationFrames': 3, 'seed': 2}}))
    camera.mock_frame_source = source
    camera.startAcquisition()
    camera.setPropertyValue('trigger_source', 1)
    camera.mock_start_time = time.time_ns() - int(1e9)      # a second of frames went by
    shown = camera.getLast()
    assert shown.shape == (64, 64)
    taken = source.camera._index
    assert 95 <= taken <= 110                              # every frame of that second
    assert camera.getLast() is shown                       # no new frame due: the same one
    camera.last_frame_number = taken - 5
    frames, _ = camera.getFrames()                         # read, not taken again
    assert len(frames) >= 5 and source.camera._index <= taken + len(frames) - 5 + 1


def _uniform(size=200, texel=0.025):
    return Specimen.from_arrays([np.ones((size, size), np.float32)], texel, key=('uniform', size))


def test_sim_frames_carry_the_pattern_and_add_up_to_widefield():
    camera = VirtualCamera(MockSample(), CameraOptics.from_property(
        {'modality': 'sim', 'simPeriodUm': 0.4, 'simModulation': 1.0, 'scatterBackground': 0}),
        0.04)
    camera.sample = type('S', (), {'specimen': _uniform(), 'seed': 0})()
    frames = [camera.expected((60, 60), FrameState(index=k)) for k in range(9)]
    widefield = VirtualCamera(camera.sample, CameraOptics.from_property(
        {'scatterBackground': 0}), 0.04).expected((60, 60))
    inner = (slice(15, 45), slice(15, 45))
    # Angle 0: stripes along x with the pattern's period (10 pixels).
    row = frames[0][30, 15:45]
    spectrum = np.abs(np.fft.rfft(row - row.mean()))
    assert np.argmax(spectrum) == 3                              # 30 px / 10 px
    assert (row.max() - row.min()) / row.mean() > 0.5
    # Three phases sum to three widefield frames (background aside).
    total = sum(frames[:3])
    assert total[inner] == pytest.approx(3 * widefield[inner], rel=0.02)
    # The next angle turns the stripes by 60 degrees.
    angle, _, _ = camera.sim_pattern(3)
    assert np.degrees(angle) == pytest.approx(60.0)


# ── SMLM ───────────────────────────────────────────────────────────────────
def test_smlm_molecules_blink_and_bleach():
    camera = _camera({'preset': 'filaments', 'modality': 'smlm', 'fluorophore': 'AF647',
                      'smlmMolecules': 20000, 'excitation': ['640'], 'activation': ['405']})
    # 10 ms frames: AF647 stays on ~20 ms under full readout light.
    state = FrameState(stage_um=(0.0, 0.0, 0.0), exposure_s=0.01, excitation=(1.0,),
                       activation=(0.0,))
    camera.expected((100, 100), state)
    on = [int((camera._molecules['state'] == 1).sum())]
    for _ in range(40):
        camera.expected((100, 100), state, advance=True)
        on.append(int((camera._molecules['state'] == 1).sum()))
    # They start on (dSTORM) and the readout drives them off within a few
    # on-times, to a sparse steady state (duty cycle ~0.001).
    assert on[0] == 20000 and 0.3 * 20000 < on[2] < 0.5 * 20000
    assert on[-1] < 0.02 * 20000
    bleached = int((camera._molecules['state'] == -1).sum())
    assert bleached > 0
    # Activation brings them back.
    lit = FrameState(exposure_s=0.1, excitation=(1.0,), activation=(1.0,))
    for _ in range(10):
        camera.expected((100, 100), lit, advance=True)
    assert (camera._molecules['state'] == 1).sum() > 3 * on[-1]
    # A bleached molecule never returns.
    assert (camera._molecules['state'] == -1).sum() >= bleached


@pytest.mark.parametrize('exposure_s', [0.01, 0.1])
def test_an_smlm_event_gives_the_dyes_photon_budget_whatever_the_exposure(exposure_s):
    """Dempsey et al. 2011: an Alexa 647 switching event is ~4000 photons; a
    short exposure spreads it over more frames, it does not shrink it."""
    from imswitch.imcontrol.model.virtual_microscope import fluorophores as dyes
    camera = _camera({'preset': 'beads', 'modality': 'smlm', 'fluorophore': 'AF647',
                      'excitation': ['640']})
    n = 20000
    mol = {'channel': np.zeros(n, dtype=int), 'state': np.ones(n, dtype=np.int8)}
    dye = dyes.get('AF647')
    first = np.ones(n, dtype=bool)                 # still in its first event
    total = np.zeros(n)
    for _ in range(int(round(1.0 / exposure_s))):  # 1 s: 50 on-times
        timeOn = camera._smlm_time_on(mol, [dye], np.array([1.0]), 0.0, exposure_s, True)
        total[first] += timeOn[first]
        first &= mol['state'] == 1
    budget = dye.blinking.photons_per_event / dye.blinking.on_time_s * total
    assert budget.mean() == pytest.approx(dye.blinking.photons_per_event, rel=0.05)
    # Half the readout power: twice as long on, the same photons.
    mol['state'][:] = 1
    first[:] = True
    total[:] = 0
    for _ in range(int(round(2.0 / exposure_s))):
        timeOn = camera._smlm_time_on(mol, [dye], np.array([0.5]), 0.0, exposure_s, True)
        total[first] += timeOn[first]
        first &= mol['state'] == 1
    half = 0.5 * dye.blinking.photons_per_event / dye.blinking.on_time_s * total
    assert half.mean() == pytest.approx(dye.blinking.photons_per_event, rel=0.05)


def test_splatted_spots_keep_their_photons():
    image = splat_gaussians(40, 40, np.array([20.3, 10.0]), np.array([19.6, 30.0]),
                            np.array([1000.0, 500.0]), 1.3)
    assert image.sum() == pytest.approx(1500.0)
    assert np.unravel_index(np.argmax(image), image.shape) == (20, 20)


# ── noise ──────────────────────────────────────────────────────────────────
def test_the_default_noise_is_the_plain_scmos_of_the_monalisa_mock():
    noise = CameraNoise()
    frame = noise.read(np.full((200, 200), 50.0), np.random.default_rng(1))
    assert frame.dtype == np.uint16
    assert frame.mean() == pytest.approx(150, abs=0.5)
    assert frame.var() == pytest.approx(50 + 1.5 ** 2 + 1 / 12, rel=0.05)
    dark = noise.read(np.zeros((200, 200)), np.random.default_rng(1))
    assert dark.mean() == pytest.approx(100, abs=0.1)


def test_an_emccd_doubles_the_shot_noise_and_an_scmos_keeps_its_pattern():
    emccd = CameraNoise.from_property({'cameraType': 'emccd', 'emGain': 300,
                                       'readNoiseCounts': 0, 'offsetCounts': 0,
                                       'bitDepth': 24, 'countsPerElectron': 1 / 300})
    frame = emccd.read(np.full((300, 300), 20.0), np.random.default_rng(2)).astype(float)
    assert frame.mean() == pytest.approx(20, rel=0.05)
    assert frame.var() / frame.mean() == pytest.approx(2.0, rel=0.1)      # excess noise
    scmos = CameraNoise.from_property({'pixelVariation': 0.5}, seed=4)
    one = scmos.read(np.zeros((50, 50)), np.random.default_rng(1)).astype(float)
    two = scmos.read(np.zeros((50, 50)), np.random.default_rng(2)).astype(float)
    assert np.corrcoef((one - 100).ravel(), (two - 100).ravel())[0, 1] > 0.3   # hot pixels
    with pytest.raises(ValueError, match='cameraType'):
        CameraNoise.from_property({'cameraType': 'film'})


def test_a_dead_detector_misses_counts():
    assert dead_time(1e6, 22e-9) == pytest.approx(1e6 / 1.022)
    assert dead_time(1e9, 22e-9) < 5e7


# ── a mock camera in ImSwitch ──────────────────────────────────────────────
class _Lasers:
    def __init__(self, enabled):
        self.enabled = enabled

    def get(self, name):
        return LaserState(self.enabled, 1.0, (0.0, 1.0), 640.0)

    def wavelength(self, name):
        return 640.0


def test_a_mock_av_camera_images_the_sample_where_its_stage_is():
    info = DetectorInfo(managerName='AVManager', forAcquisition=True, managerProperties={
        'cameraListIndex': 'mock', 'cameraPixelSizeUm': 0.1, 'avcam': {'exposure': 100},
        'mockRandomSeed': 3,
        'mockSample': {'image': 'tubulin', 'stage': {'x': ['Stage', 'X'], 'y': ['Stage', 'Y']},
                       'excitation': ['640']}})
    camera = AVManager(info, 'Camera')
    try:
        assert camera.imagesVirtualSample
        attributes = {('Positioner', 'Stage', 'X', 'Position'): 0.0,
                      ('Positioner', 'Stage', 'Y', 'Position'): 0.0}
        camera.attachMockPositionerStates(PositionerStates(attributes))
        camera.attachMockLaserStates(_Lasers(True))
        camera.crop(hpos=0, vpos=0, hsize=256, vsize=256)
        first = camera.getLatestFrame().astype(float)
        assert first.shape == (256, 256) and first.std() > 5
        attributes[('Positioner', 'Stage', 'X', 'Position')] = 2.0         # µm
        moved = camera.getLatestFrame().astype(float)
        assert _shift(first, moved) == [0, 20]
        camera.attachMockLaserStates(_Lasers(False))
        dark = camera.getLatestFrame().astype(float)
        assert dark.mean() < first.mean() and dark.std() < 5
    finally:
        camera.closeEvent()


def test_a_mock_av_camera_without_a_sample_is_unchanged():
    info = DetectorInfo(managerName='AVManager', forAcquisition=True, managerProperties={
        'cameraListIndex': 'mock', 'avcam': {'exposure': 100}})
    camera = AVManager(info, 'Camera')
    try:
        assert not camera.imagesVirtualSample
        assert camera.getLatestFrame().dtype == np.uint16
    finally:
        camera.closeEvent()


def test_a_stage_is_named_by_positioner_or_by_axes():
    assert Stage.from_property('XY').x.positioner == 'XY'
    stage = Stage.from_property({'x': ['A', 'X', 0.5], 'y': 'B'})
    assert (stage.x.um_per_unit, stage.y.positioner, stage.y.axis) == (0.5, 'B', 'Y')
    states = PositionerStates({('Positioner', 'A', 'X', 'Position'): 4.0})
    assert states.stage_um(stage) == (2.0, 0.0, 0.0)
    with pytest.raises(ValueError, match='stage'):
        Stage.from_property({'x': 'A', 'y': [1]})


def test_render_is_the_scripting_entry():
    frame = render('vimentin', shape=(64, 64), pixel_um=0.2)
    assert frame.shape == (64, 64) and frame.max() > 10 * frame.min()
    noisy = render({'preset': 'beads'}, shape=(32, 32), noise=True, seed=1)
    assert noisy.dtype == np.uint16


# ── shipped setups ─────────────────────────────────────────────────────────
def _setup(name):
    return json.loads(next(SETUPS.rglob(name)).read_text(encoding='utf-8'))


def test_the_sted_demo_scans_vimentin_with_a_donut():
    from imswitch import demo
    from imswitch.imcontrol.model.virtual_microscope.pointscan import PointScanOptics
    _rel, path = demo.shippedSetupOf(demo.findDemo('sted'))
    assert Path(path).name == 'sted_mock_setup.json'
    setup = _setup('sted_mock_setup.json')
    apd = setup['detectors']['APD']['managerProperties']['mockSample']
    optics = PointScanOptics.from_property(apd)
    assert optics.modality == 'sted' and optics.sted.depletion[0].name in setup['lasers']
    assert setup['lasers'][optics.sted.depletion[0].name]['wavelength'] == 775
    assert apd['image'] == 'vimentin'
    assert list(setup['detectors']) == ['APD']        # STED alone: the camera is etSTED's
    assert demo.findDemo('confocal') is not None


def test_the_default_setup_camera_sees_the_cells_its_apd_scans():
    setup = _setup('example_no_hardware.json')
    camera = setup['detectors']['Mock Camera']['managerProperties']['mockSample']
    apd = setup['detectors']['Mock point detector']['managerProperties']['mockSample']
    assert MockSample.from_property(camera, require_axes=False).specimen is \
        MockSample.from_property(apd).specimen
    for axis in camera['stage'].values():
        assert axis[0] in setup['positioners']


def test_the_monalisa_demo_images_the_mitochondria():
    from imswitch.imcontrol.model.virtual_microscope.lattice import MockLattice
    setup = _setup('simple_monalisa_mock_scan_setup.json')
    lattice = MockLattice.from_property(setup['detectors']['Camera']['managerProperties']
                                        ['mockSample'])
    assert lattice.sample.image == 'omp25'
    frame = lattice.expected_counts((128, 128), 0.075)
    assert frame.max() > 3 * lattice.offset_counts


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
