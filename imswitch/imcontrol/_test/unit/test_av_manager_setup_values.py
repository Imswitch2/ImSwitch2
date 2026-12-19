"""An AV camera's detector settings start at the setup's ``cameraSettings`` values."""
from imswitch.imcontrol.model import DetectorInfo
from imswitch.imcontrol.model.managers.detectors.AVManager import AVManager


def _manager(avcam):
    info = DetectorInfo(analogChannel=None, digitalLine=None, managerName='AVManager',
                        simulate='always', managerProperties={'cameraSettings': avcam,
                                           'cameraPixelSizeUm': 0.1},
                        forAcquisition=True)
    return AVManager(info, 'Camera')


def test_the_exposure_gain_and_black_level_are_the_setups():
    """A default of 100 ms put every AV camera at 100 ms once the detector
    settings were applied, whatever the setup said: the STORM demo ran at
    100 ms, not its 20 (audit 2026-12-18)."""
    manager = _manager({'exposure': 20, 'gain': 3, 'blacklevel': 50})
    assert manager.parameters['exposure'].value == 20
    assert manager.parameters['gain'].value == 3
    assert manager.parameters['blacklevel'].value == 50
    manager.setParameter('exposure', manager.parameters['exposure'].value)
    assert manager._camera.getPropertyValue('exposure') == 20


def test_without_them_the_defaults_stay():
    manager = _manager({})
    assert manager.parameters['exposure'].value == 100
    assert manager.parameters['gain'].value == 1
