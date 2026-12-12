"""The shipped STORM mock (``storm_mock_setup.json``) on its real managers:
a mock camera in the SMLM modality on the tubulin cell, a 647 nm readout and
a 405 nm activation laser with simulated calibrations. The frames blink:
the cell, then single molecules with Alexa 647's photons."""
import json
from pathlib import Path

import numpy as np
import pytest

from imswitch import imcontrol
from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.imcontrol.controller.CommunicationChannel import CommunicationChannel
from imswitch.imcontrol.controller.MasterController import MasterController
from imswitch.imcontrol.model import setupfolder
from imswitch.imcontrol.model.calibrations.record import Calibration
from imswitch.imcontrol.model.virtual_microscope import fluorophores as dyes
from imswitch.imcontrol.model.virtual_microscope.illumination import LaserState
from imswitch.imcontrol.view import ViewSetupInfo

pytestmark = pytest.mark.nohardware

SETUP = 'storm_mock_setup.json'
CALIBRATIONS = (Path(__file__).resolve().parents[3] / '_data' / 'user_defaults'
                / 'calibrations' / 'sim')


class _Main:
    def __init__(self):
        self.controllers = {}
        self._moduleCommChannel = ModuleCommunicationChannel()
        self._moduleCommChannel.register(imcontrol)


class _Lasers:
    """The lasers as the Laser widget would have set them: a share of full
    power each (0: off)."""

    def __init__(self, **levels):
        self.levels = levels

    def get(self, name):
        level = self.levels[name]
        return LaserState(level > 0, level, (0.0, 1.0), self.wavelength(name))

    def wavelength(self, name):
        return float(name.split()[0])


def _data():
    return json.loads(Path(setupfolder.shippedSetupPath(SETUP)).read_text(encoding='utf-8'))


@pytest.fixture
def master(qapp):
    setup = ViewSetupInfo.from_dict(_data(), infer_missing=True)
    main = _Main()
    master = MasterController(setup, CommunicationChannel(main, setup), main._moduleCommChannel)
    yield master
    master.closeEvent()


def test_the_setup_is_a_camera_two_lasers_and_a_stage_on_alexa_647():
    data = _data()
    block = data['detectors']['Camera']['managerProperties']['mockSample']
    assert block['modality'] == 'smlm' and block['fluorophore'] == 'AF647'
    # The sample is one key: another virtual sample can take its place.
    assert block['image'] == 'tubulin'
    assert set(block['excitation']) | set(block['activation']) == set(data['lasers'])
    assert {axis[0] for axis in block['stage'].values()} == set(data['positioners'])
    assert 'smlm-localizer' in data['processing']['reconstructors']
    for laser in data['lasers'].values():
        cid = laser['managerProperties']['calibrationId']
        record = json.loads((CALIBRATIONS / f'{cid}.calib.json').read_text(encoding='utf-8'))
        assert record['id'] == cid and record['device']['wavelengthNm'] == laser['wavelength']
        assert Calibration.from_dict(record).contentHash() == record['contentHash']
        assert record['validRange'] == [laser['valueRangeMin'], laser['valueRangeMax']]


def test_the_frames_show_the_cell_and_then_blinking_single_molecules(master):
    camera = master.detectorsManager['Camera']
    assert camera.imagesVirtualSample
    virtual = camera._virtualCamera
    assert virtual.optics.modality == 'smlm'
    assert [laser.name for laser in virtual.optics.excitation] == ['647 (EXC)']
    assert [laser.name for laser in virtual.optics.activation] == ['405 (ACT)']
    blinking = dyes.get('AF647').blinking
    assert f'{blinking.photons_per_event:.0f} photons per switching event' \
        in virtual.smlm_summary()
    exposure_s = float(camera._camera.exposure) * 1e-3
    assert exposure_s == pytest.approx(0.02)
    camera.crop(hpos=0, vpos=0, hsize=400, vsize=400)
    offset = virtual.optics.noise.offset_counts

    # Lasers off: nothing but the camera's offset and read noise.
    camera.attachMockLaserStates(_Lasers(**{'647 (EXC)': 0.0, '405 (ACT)': 0.0}))
    dark = camera.getLatestFrame().astype(float)
    assert dark.shape == (400, 400)
    assert dark.mean() == pytest.approx(offset, abs=1.0) and dark.std() < 5

    # 647 nm at full power: the first frame is the whole cell, every
    # molecule on; some frames later a sparse set of single molecules.
    camera.attachMockLaserStates(_Lasers(**{'647 (EXC)': 1.0, '405 (ACT)': 0.0}))
    first = camera.getLatestFrame().astype(float)
    assert first.mean() > 10 * offset
    for _ in range(40):
        camera.getLatestFrame()
    states = virtual._molecules['state']
    total = states.size
    assert total == 500000
    level = virtual.optics.excitation[0].efficiency            # full power, of the reference
    assert level == 4.0
    onNow = int((states == 1).sum())
    assert 0.3 < onNow / (total * blinking.duty_cycle(level)) < 3.0
    frames = np.array([camera.getLatestFrame().astype(float) for _ in range(20)])
    background = np.median(frames)
    assert background < 3 * offset < first.mean()
    # A molecule on for a whole frame at full power gives nearly its event's
    # photons: spots far above the background's noise, in few pixels.
    spots = frames > background + 10 * np.sqrt(background)
    assert 0 < spots.mean() < 0.01
    brightest = frames.max(axis=(1, 2)) - background
    assert np.median(brightest) > 150

    # The 405 nm light brings dark molecules back.
    camera.attachMockLaserStates(_Lasers(**{'647 (EXC)': 1.0, '405 (ACT)': 1.0}))
    for _ in range(20):
        camera.getLatestFrame()
    assert int((states == 1).sum()) > 5 * onNow
