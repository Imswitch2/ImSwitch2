"""The virtual microscope's camera modalities and the mock cameras that use
them: widefield, SIM, SMLM and light sheet; noise; a mock camera that follows
its stage and its lasers; the shipped setups that use them."""
import json
from pathlib import Path

import numpy as np
import pytest

from imswitch.imcontrol.model import DetectorInfo
from imswitch.imcontrol.model.managers.detectors.AVManager import AVManager
from imswitch.imcontrol.model.virtual_microscope import fluorophores as dyes
from imswitch.imcontrol.model.virtual_microscope.camera import (
    CameraOptics, FrameState, VirtualCamera,
)
from imswitch.imcontrol.model.virtual_microscope.illumination import (
    LaserState, PositionerStates,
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


@pytest.mark.parametrize('block', [{'preset': 'cells'}, {'image': 'tubulin'}])
def test_a_focus_drive_far_from_focus_gives_a_dim_blur_not_an_error(block):
    """The Autofocus panel's default sweep takes Z 50 µm from focus. The blur
    is then wider than the specimen, whose coarse grid shrank to one row and
    made every frame raise IndexError."""
    camera = _camera(dict(block))
    focused = camera.expected((64, 64), FrameState(stage_um=(0.0, 0.0, 0.0)))
    for z in (5.0, 50.0, -50.0, 500.0):
        far = camera.expected((64, 64), FrameState(stage_um=(0.0, 0.0, z)))
        assert far.shape == (64, 64) and np.isfinite(far).all()
        assert far.max() < focused.max()
        assert np.ptp(far) < np.ptp(focused)


def test_the_lasers_light_the_stains_they_excite():
    camera = _camera({'preset': 'cells', 'fluorophore': 'AF488',
                      'excitation': {'488': {'wavelengthNm': 488}, '640': {'wavelengthNm': 640}}})
    blue = camera.expected((64, 64), FrameState(excitation=(1.0, 0.0)))
    red = camera.expected((64, 64), FrameState(excitation=(0.0, 1.0)))
    dark = camera.expected((64, 64), FrameState(excitation=(0.0, 0.0)))
    assert blue.mean() > 10 * red.mean()
    assert red.max() == pytest.approx(dark.max()) and dark.max() < 1.0


def test_widefield_bleaches_where_it_lights():
    camera = _camera({'preset': 'cells', 'bleachHalfLifeS': 0.5})
    first = camera.expected((64, 64), FrameState(exposure_s=0.5), advance=True)
    second = camera.expected((64, 64), FrameState(exposure_s=0.5))
    background = 2000 * 5 * 0.03
    # Away from the frame's edge: there the blur brings in light from the
    # unlit, unbleached sample just outside the field.
    inner = (slice(6, -6), slice(6, -6))
    assert (second - background)[inner].sum() == pytest.approx(
        0.5 * (first - background)[inner].sum(), rel=0.05)


def test_a_free_running_mock_camera_shows_its_events_live(monkeypatch):
    """The live view only looks at the camera; a free-running camera takes
    a frame every frame period whether or not it is read, so its events --
    which come with frames -- show. They never did in the etSTED demo
    (reported 2026-12-02). A recording then reads the frames a look took
    without taking them again.

    The camera's clock is the test's: on the wall clock the second look came
    after the next 10 ms frame was due whenever the first one (a hundred
    frames to take) was slow, and "the same frame" failed for no fault of
    the camera."""
    import types
    from imswitch.imcontrol.model.interfaces import hamamatsu_mock
    from imswitch.imcontrol.model.interfaces.hamamatsu_mock import MockHamamatsu
    from imswitch.imcontrol.model.virtual_microscope.camera import CameraFrames
    now_ns = [1_000_000_000_000]
    monkeypatch.setattr(hamamatsu_mock, 'time',
                        types.SimpleNamespace(time_ns=lambda: now_ns[0]))
    frame_ns = 10_000_000                                  # 100 frames a second
    camera = MockHamamatsu()
    camera.setPropertyValue('subarray_hsize', 64)
    camera.setPropertyValue('subarray_vsize', 64)
    camera.setPropertyValue('internal_frame_rate', 100)
    source = CameraFrames(_camera({'preset': 'beads', 'events': {
        'everyFrames': 10, 'durationFrames': 3, 'seed': 2}}))
    camera.mock_frame_source = source
    camera.startAcquisition()
    camera.setPropertyValue('trigger_source', 1)
    now_ns[0] += 100 * frame_ns                            # a second of frames went by
    shown = camera.getLast()
    assert shown.shape == (64, 64)
    taken = source.camera._index
    assert taken == 100                                    # every frame of that second
    assert camera.getLast() is shown                       # no new frame due: the same one
    now_ns[0] += frame_ns - 1
    assert camera.getLast() is shown                       # ... up to the end of its period
    assert source.camera._index == taken
    now_ns[0] += 1                                         # the next frame is due
    following = camera.getLast()
    assert following is not shown and source.camera._index == taken + 1
    taken += 1
    camera.last_frame_number = taken - 5
    frames, _ = camera.getFrames()                         # read, not taken again
    assert len(frames) == 5 and source.camera._index == taken
    assert frames[-1] is camera.getLast()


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
    # Frames of half an on-time at the reference readout light.
    onTime = dyes.get('AF647').blinking.on_time_s
    state = FrameState(stage_um=(0.0, 0.0, 0.0), exposure_s=0.5 * onTime, excitation=(1.0,),
                       activation=(0.0,))
    camera.expected((100, 100), state)
    on = [int((camera._molecules['state'] == 1).sum())]
    for _ in range(40):
        camera.expected((100, 100), state, advance=True)
        on.append(int((camera._molecules['state'] == 1).sum()))
    # They start on (dSTORM) and the readout drives them off within a few
    # on-times, to a sparse steady state (duty cycle 0.0005).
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


def test_alexa_647_blinks_as_dempsey_2011_measured_it():
    """Table 1 of Dempsey et al., Nat. Methods 8, 1027 (2011): photons per
    switching event, duty cycle, survival after 400 s, switching cycles."""
    for name, thiol in (('AF647', 'MEA'), ('AF647-BME', 'BME'), ('Alexa 647', 'MEA')):
        photons, duty, survival, cycles = dyes.AF647_DEMPSEY_2011[thiol]
        blinking = dyes.get(name).blinking
        assert blinking.photons_per_event == photons and blinking.events == cycles
        assert blinking.duty_cycle() == pytest.approx(duty)
        # One chance in `cycles` per cycle: what is left after 400 s.
        period = blinking.on_time_s + blinking.dark_time_s
        assert np.exp(-400.0 / (cycles * period)) == pytest.approx(survival)
    mea = dyes.get('AF647').blinking
    assert (mea.photons_per_event, mea.events) == (3823.0, 14.0)
    assert mea.on_time_s == pytest.approx(0.0767, abs=1e-4)
    assert mea.dark_time_s == pytest.approx(153.3, abs=0.1)
    # More readout light: shorter events, a lower duty cycle; activation raises it.
    assert mea.duty_cycle(4.0) == pytest.approx(0.0005 / 4, rel=0.01)
    assert mea.duty_cycle(1.0, activation=1.0) > 20 * mea.duty_cycle()
    with pytest.raises(ValueError, match='duty cycle'):
        dyes.Blinking.from_dempsey(3823, 1.5, 0.83, 14)


def test_smlm_frames_have_the_dyes_duty_cycle_and_photons_per_event():
    """In the frames themselves: the share of molecules on at equilibrium is
    the duty cycle, and the photons of all frames over the switching events
    in them are the dye's photons per event -- at the reference readout and
    at four times it (shorter events, the same photons)."""
    blinking = dyes.get('AF647').blinking
    for level in (1.0, 4.0):
        camera = _camera({'preset': 'filaments', 'modality': 'smlm', 'fluorophore': 'AF647',
                          'smlmMolecules': 200000, 'smlmBackground': 0,
                          'excitation': {'647': level}, 'activation': ['405']}, seed=5)
        state = FrameState(exposure_s=0.02, excitation=(level,), activation=(0.0,))
        shape = (700, 700)                       # the whole 60 um specimen
        for _ in range(60):                      # past the first switch-off
            camera.expected(shape, state, advance=True)
        states = camera._molecules['state']
        drawn = []
        draw = camera._smlm_time_on
        camera._smlm_time_on = lambda *a, **kw: drawn.append(draw(*a, **kw)) or drawn[-1]
        onShare, photons, events = [], 0.0, 0
        for _ in range(400):
            before = states.copy()
            photons += float(camera.expected(shape, state, advance=True).sum())
            # An event begins when a dark molecule is on for part of the
            # frame, whether or not it is still on at its end.
            events += int(((before == 0) & (drawn[-1] > 0)).sum())
            onShare.append(float((states == 1).sum()) / float((states >= 0).sum()))
        assert np.mean(onShare) == pytest.approx(blinking.duty_cycle(level), rel=0.2)
        # Events that began before the window pay into it, those that begin
        # at its end pay out of it: equal on average.
        assert photons / events == pytest.approx(blinking.photons_per_event, rel=0.25)


def test_smlm_restains_a_sample_whose_dye_does_not_blink():
    """The shipped samples are ATTO 647N: in the SMLM modality the block's
    ``fluorophore`` is the dye they blink as (Alexa 647 in MEA by default),
    so any specimen can be the STORM sample."""
    for block, dye in (({}, 'AF647'), ({'fluorophore': 'AF647-BME'}, 'AF647-BME'),
                       ({'fluorophore': 'ATTO647N'}, 'AF647')):
        camera = _camera(dict({'image': 'tubulin', 'modality': 'smlm', 'smlmMolecules': 1000},
                              **block))
        assert camera.sample.specimen.channels[0].fluorophore == 'ATTO647N'
        assert [d.name for d in camera._smlm_dyes(camera.sample.specimen)] == [dye]
        assert f'1000 molecules of {dye}' in camera.smlm_summary()


def test_the_smlm_camera_is_dark_with_its_lasers_off():
    camera = _camera({'preset': 'filaments', 'modality': 'smlm', 'smlmMolecules': 5000,
                      'smlmBackground': 100, 'excitation': ['647']})
    off = FrameState(exposure_s=0.02, excitation=(0.0,))
    on = FrameState(exposure_s=0.02, excitation=(1.0,))
    assert camera.expected((64, 64), off, advance=True).max() == 0.0
    # Nothing switched while it was dark: every molecule is still on.
    assert (camera._molecules['state'] == 1).all()
    lit = camera.expected((64, 64), on)
    assert lit.min() == pytest.approx(20.0)      # 100 per 100 ms, in 20 ms
    assert lit.max() > 100.0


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


def test_the_virtual_stage_is_where_the_manager_sent_it_not_where_the_gui_last_published():
    """An autofocus or tiling search moves the axis from a worker thread; the
    controller publishes the position from a GUI timer later. The frame taken
    right after the move must already show the new plane."""

    class _Axis:
        def __init__(self, z):
            self.position = {'Z': z}

    managers = {'Focus': _Axis(2.0)}
    attributes = {('Positioner', 'Focus', 'Z', 'Position'): 0.0,     # not yet republished
                  ('Positioner', 'Stage', 'X', 'Position'): 5.0}     # no manager: the attribute
    states = PositionerStates(attributes, lambda: managers)
    assert states.position('Focus', 'Z') == 2.0
    assert states.position('Stage', 'X') == 5.0
    managers['Focus'].position['Z'] = float('nan')                   # unusable: the attribute
    assert states.position('Focus', 'Z') == 0.0
    assert PositionerStates(attributes).position('Focus', 'Z') == 0.0
    assert PositionerStates(attributes, lambda: None).position('Focus', 'Z') == 0.0


def test_a_mock_av_camera_without_a_sample_is_unchanged():
    info = DetectorInfo(managerName='AVManager', forAcquisition=True, managerProperties={
        'cameraListIndex': 'mock', 'avcam': {'exposure': 100}})
    camera = AVManager(info, 'Camera')
    try:
        assert not camera.imagesVirtualSample
        assert camera.getLatestFrame().dtype == np.uint16
    finally:
        camera.closeEvent()


# ── shipped setups ─────────────────────────────────────────────────────────
def _setup(name):
    return json.loads(next(SETUPS.rglob(name)).read_text(encoding='utf-8'))


def test_the_default_setup_camera_sees_the_cells_its_apd_scans():
    setup = _setup('example_no_hardware.json')
    camera = setup['detectors']['Mock Camera']['managerProperties']['mockSample']
    apd = setup['detectors']['Mock point detector']['managerProperties']['mockSample']
    assert MockSample.from_property(camera, require_axes=False).specimen is \
        MockSample.from_property(apd).specimen
    for axis in camera['stage'].values():
        assert axis[0] in setup['positioners']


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
