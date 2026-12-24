"""The shipped complete widefield mock (``widefield_mock_setup.json``) on its
real managers: a mock camera on the tubulin cell that follows the laser, the
XY stage and the focus drive, with every panel a camera rig uses listed and
configured."""
import json
from pathlib import Path

import numpy as np
import pytest

from imswitch import imcontrol
from imswitch.imcommon.controller import ModuleCommunicationChannel
from imswitch.imcontrol.controller.CommunicationChannel import CommunicationChannel
from imswitch.imcontrol.controller.MasterController import MasterController
from imswitch.imcontrol.model import panels, setupfolder
from imswitch.imcontrol.view import ViewSetupInfo

pytestmark = pytest.mark.nohardware

SETUP = 'widefield_mock_setup.json'
LASER, STAGE, FOCUS = '640', 'Stage XY', 'Focus Z'


class _Main:
    def __init__(self):
        self.controllers = {}
        self._moduleCommChannel = ModuleCommunicationChannel()
        self._moduleCommChannel.register(imcontrol)


def _data():
    return json.loads(Path(setupfolder.shippedSetupPath(SETUP)).read_text(encoding='utf-8'))


class _Rig:
    """The managers of the setup, and the shared attributes the Laser and
    Positioner panels publish. The mock camera reads the lasers from those
    attributes and the stage from the positioner managers (where an axis was
    sent), so ``stage`` moves both, as the Positioner panel does."""

    def __init__(self):
        setup = ViewSetupInfo.from_dict(_data(), infer_missing=True)
        main = _Main()
        self.channel = CommunicationChannel(main, setup)
        self.master = MasterController(setup, self.channel, main._moduleCommChannel)
        self.camera = self.master.detectorsManager['Camera']
        self.attributes = self.channel.sharedAttrs

    def laser(self, enabled, value):
        self.attributes[('Laser', LASER, 'Enabled')] = enabled
        self.attributes[('Laser', LASER, 'Value')] = value

    def stage(self, x=0.0, y=0.0, z=0.0):
        for name, axis, value in ((STAGE, 'X', x), (STAGE, 'Y', y), (FOCUS, 'Z', z)):
            self.master.positionersManager[name].setPosition(value, axis)
            self.attributes[('Positioner', name, axis, 'Position')] = value

    def frame(self):
        return np.asarray(self.camera.getLatestFrame()).astype(float)


@pytest.fixture
def rig(qapp):
    rig = _Rig()
    yield rig
    rig.master.closeEvent()


def test_the_setup_lists_every_panel_of_a_camera_rig_and_configures_each():
    data = _data()
    listed = set(data['availableWidgets'])
    assert {'Laser', 'Positioner', 'Autofocus', 'Tiling', 'Timelapse', 'SetupModes'} <= listed
    # A panel that reads a setup section stays silent without it.
    for key in listed:
        section = panels.PANELS[key].section
        assert section is None or section in data, f'{key} needs "{section}"'
    assert not [key for key in listed if panels.PANELS[key].experimental]

    block = data['detectors']['Camera']['managerProperties']['mockSample']
    assert block['excitation'] == [LASER] and LASER in data['lasers']
    assert {axis[0] for axis in block['stage'].values()} == set(data['positioners'])
    assert data['tiling']['xyPositioner'] == STAGE
    assert data['autofocus']['positioner'] == FOCUS
    assert data['nidaq']['simulation'] is True


def test_a_tiling_with_the_default_step_overlaps_and_covers_the_cell():
    data = _data()
    pixelUm = data['detectors']['Camera']['managerProperties']['cameraPixelSizeUm']
    fieldUm = data['detectors']['Camera']['managerProperties']['mockSensorSizePx'][0] * pixelUm   # full chip
    tiling = data['tiling']
    step = tiling['defaultTileStepUm']
    assert step < fieldUm
    covered = step * (tiling['defaultTilesX'] - 1) + fieldUm
    assert covered >= 44.4                      # the tubulin sample's long side, in um


def test_every_device_is_a_configured_mock(rig):
    assert rig.master.nidaqManager.isSimulated is True
    assert rig.camera.imagesVirtualSample
    assert rig.camera.shape == (1024, 1024)
    assert set(rig.master.positionersManager[STAGE].position) == {'X', 'Y'}
    assert set(rig.master.positionersManager[FOCUS].position) == {'Z'}


def test_the_camera_is_dark_until_the_laser_is_on_and_follows_its_power(rig):
    rig.stage()
    rig.laser(False, 0.0)
    dark = rig.frame()
    rig.laser(True, 1.0)
    dim = rig.frame()
    rig.laser(True, 5.0)
    bright = rig.frame()
    assert dark.max() < 150                     # the camera offset and its noise
    assert bright.max() > 1000
    assert dark.mean() < dim.mean() < bright.mean()


def test_the_stage_moves_the_field_off_the_cell_and_the_focus_drive_blurs_it(rig):
    rig.laser(True, 5.0)
    rig.stage()
    onCell = rig.frame()
    rig.stage(x=60.0)
    offCell = rig.frame()
    assert offCell.max() < 0.5 * onCell.max()

    rig.stage(z=2.0)
    defocused = rig.frame()
    assert defocused.var() < 0.5 * onCell.var()
    # Defocus spreads the light without losing it.
    assert defocused.mean() == pytest.approx(onCell.mean(), rel=0.1)
