"""Format 1 key names of the detector managers reach the managers under their
format 2 names: ``DetectorInfo`` upgrades them (see ``setup_migration.DEVICE_RULES``)."""
from unittest.mock import Mock

import pytest

from imswitch.imcontrol.model import DetectorInfo
from imswitch.imcontrol.model.managers.detectors.APDManager import APDManager
from imswitch.imcontrol.model.managers.detectors.PMTManager import PMTManager
from imswitch.imcontrol.model.managers.detectors.PiCamManager import PiCamManager
from imswitch.imcontrol.model.managers.detectors.PhotometricsManager import PhotometricsManager
from imswitch.imcontrol.model.managers.detectors.AVManager import AVManager
from imswitch.imcontrol.model.managers.detectors.HamamatsuManager import HamamatsuManager
from imswitch.imcontrol.model.managers.detectors.TISManager import TISManager
from imswitch.imcontrol.model.managers.detectors.ThorCamTSIManager import ThorCamTSIManager


def _info(manager, props, **kwargs):
    return DetectorInfo(analogChannel=None, digitalLine=None, managerName=manager,
                        managerProperties=props, forAcquisition=True, forFocusLock=False,
                        **kwargs)


def _nidaq():
    nidaq = Mock()
    nidaq.sigScanBuilt = Mock()
    nidaq.sigScanStarted = Mock()
    return nidaq


def test_apd_reads_the_upgraded_mock_keys():
    info = _info('APDManager', {'ctrInputLine': 0, 'terminal': '/Dev1/PFI0', 'deviceName': 'Dev1',
                                'mock_photon_count_mean': 123.0, 'mock_photon_count_max': 456,
                                'mock_random_seed': 7})
    apd = APDManager(info, 'APD', _nidaq())
    assert (apd._mock_photon_count_mean, apd._mock_photon_count_max, apd._mock_random_seed) == \
        (123.0, 456, 7)


def test_pmt_reads_the_upgraded_keys():
    info = _info('PMTManager', {'analogInputLine': 0, 'deviceName': 'Dev1', 'offset_v': 0.25,
                                'mock_voltage_min': -1.0, 'mock_voltage_max': 2.0,
                                'mock_voltage_mean': 0.5, 'mock_voltage_noise_std': 0.1,
                                'mock_random_seed': 3})
    pmt = PMTManager(info, 'PMT', _nidaq())
    assert (pmt._offset_v, pmt._mock_voltage_min, pmt._mock_voltage_max,
            pmt._mock_voltage_mean, pmt._mock_voltage_noise_std, pmt._mock_random_seed) == \
        (0.25, -1.0, 2.0, 0.5, 0.1, 3)


def test_av_reads_the_upgraded_keys():
    info = _info('AVManager', {'cameraListIndex': 3, 'avcam': {'exposure': 10}})
    assert info.managerProperties['index'] == 3
    assert info.managerProperties['cameraSettings'] == {'exposure': 10}
    assert 'cameraListIndex' not in info.managerProperties
    assert AVManager(info, 'cam').runtimeMode.name == 'MOCK'


def test_hamamatsu_reads_the_upgraded_keys():
    info = _info('HamamatsuManager', {'cameraListIndex': 'mock', 'cameraSerialNumber': '001',
                                      'hamamatsu': {'subarray_hsize': 640, 'subarray_vsize': 480}})
    manager = HamamatsuManager(info, 'ham')
    try:
        assert manager._cameraId == ''  # the sentinel index is gone
        assert info.simulate == 'always'
        assert manager._cameraSerialSelector == '001'
        assert tuple(manager.fullShape) == (2048, 2048)
    finally:
        manager.close()


def test_photometrics_reads_the_upgraded_keys():
    info = _info('PhotometricsManager', {'cameraListIndex': 2, 'Photometrics': {}})
    assert info.managerProperties == {'index': 2, 'cameraSettings': {}}
    assert 'Mock Photometrics camera' in PhotometricsManager(info, 'cam').model


def test_picam_reads_the_upgraded_keys(monkeypatch):
    def _fail(self, host, port):
        raise AssertionError('the real camera must not be opened')

    monkeypatch.setattr(PiCamManager, '_getPiCamObj', _fail)
    info = _info('PiCamManager', {'cameraHost': '192.0.2.1', 'cameraPort': 1, 'picam': {}},
                 simulate='always')
    assert info.managerProperties['host'] == '192.0.2.1'
    assert info.managerProperties['port'] == 1 and 'cameraPort' not in info.managerProperties
    assert info.managerProperties['cameraSettings'] == {}
    assert PiCamManager(info, 'cam').runtimeMode.name == 'MOCK'


def test_tis_reads_the_upgraded_keys():
    info = _info('TISManager', {'cameraListIndex': 2,
                                'tis': {'image_width': 320, 'image_height': 240}})
    assert info.managerProperties['cameraSettings'] == {'image_width': 320, 'image_height': 240}
    manager = TISManager(info, 'cam')
    assert manager._cameraId == 2
    assert manager._startupCameraProperties == {'image_width': 320, 'image_height': 240}


def test_thorcam_reads_the_upgraded_keys():
    info = _info('ThorCamTSIManager', {'cameraSerial': 'MOCK_TSI',
                                       'defaults': {'operation_mode': 'Hardware', 'exposure_us': 2000,
                                                    'trigger_polarity': 'Active Low',
                                                    'frame_rate': 12, 'gain': 3}})
    assert info.managerProperties['serial'] == 'MOCK_TSI'
    assert info.managerProperties['cameraSettings'] == {
        'operationMode': 'Hardware', 'exposureUs': 2000, 'triggerPolarity': 'Active Low',
        'frameRateHz': 12, 'gain': 3}
    manager = ThorCamTSIManager(info, 'cam')
    assert manager.getChunk().ndim == 3 and len(manager.getChunk()) == 0  # Hardware mode read from cameraSettings
