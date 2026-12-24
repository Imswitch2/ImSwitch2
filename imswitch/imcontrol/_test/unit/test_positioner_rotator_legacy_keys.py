"""Format 1 property names of the positioner and rotator managers reach the
manager under their format 2 names: the info class upgrades them first."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from imswitch.imcontrol.model.SetupInfo import PositionerInfo, RotatorInfo


def _positioner(manager, axes=('X', 'Y', 'Z'), **props):
    return PositionerInfo(managerName=manager, axes=list(axes), forPositioning=True,
                          managerProperties=props)


def test_esp32_reads_the_old_speed_and_factor_names():
    from imswitch.imcontrol.model.managers.positioners.ESP32StageManager import ESP32StageManager
    stage = ESP32StageManager(
        _positioner('ESP32StageManager', rs232device='board', SPEED=750, PHYS_FACTOR=4),
        'esp32', rs232sManager={'board': MagicMock()})
    assert (stage.SPEED, stage.PHYS_FACTOR) == (750, 4)


def test_grbl_reads_the_old_conversion_factor_names():
    from imswitch.imcontrol.model.managers.positioners.GRBLStageManager import GRBLStageManager
    stage = GRBLStageManager(
        _positioner('GRBLStageManager', rs232device='board',
                    PHYS_TO_GRBL_FAC=2, PHYS_TO_GRBL_FAC_Z=3),
        'grbl', rs232sManager={'board': SimpleNamespace(_board=MagicMock())})
    assert (stage._physToGrblFac, stage._physToGrblFacZ) == (2, 3)


def test_kdc101_reads_the_old_conversion_names_and_unit():
    from imswitch.imcontrol.model.managers.positioners.KDC101PositionerManager import (
        KDC101PositionerManager)
    stage = KDC101PositionerManager(
        _positioner('KDC101PositionerManager', axes=('R',), port='MOCK_COM15',
                    posConvFac=10, velConvFac=2, accConvFac=4, unit='deg'), 'R')
    assert stage.positionUnit == 'deg'
    assert (stage._posConvFac, stage._velConvFac, stage._accConvFac) == (10, 2, 4)


def test_kinesis_stage_reads_the_old_serial_and_unit_names():
    from imswitch.imcontrol.model.managers.positioners.KinesisStageManager import (
        KinesisStageManager)
    stage = KinesisStageManager(
        _positioner('KinesisStageManager', axes=('X', 'Y'), snr='MOCK_12345', unitsPerUm=10.0),
        'XY')
    assert stage._snr == '12345'                      # MOCK_ stripped, then renamed
    assert stage._driver_units_per_position_unit == 10.0


def test_kinesis_rotator_reads_the_old_serial_and_counts_names():
    from imswitch.imcontrol.model.managers.rotators.KinesisRotatorManager import (
        KinesisRotatorManager)
    rotator = KinesisRotatorManager(
        RotatorInfo(managerName='KinesisRotatorManager',
                    managerProperties={'snr': 'MOCK_555', 'unitsPerDegree': 100.0}), 'k10')
    assert rotator._snr == '555'
    assert rotator._units_per_dg == 100.0


def test_standa_rotator_reads_the_old_index_name(monkeypatch):
    from imswitch.imcontrol.model.managers.rotators.StandaRotatorManager import (
        StandaRotatorManager)
    info = RotatorInfo(managerName='StandaRotatorManager', simulate='always',
                       managerProperties={'motorListIndex': 3, 'ximcLibLocation': None,
                                          'stepsPerTurn': 400, 'microstepsPerStep': 256})
    assert StandaRotatorManager(info, 'R')._device_id == 3


def test_piezoconcept2_reads_the_old_range_name():
    from imswitch.imcontrol.model.managers.positioners.PiezoconceptZManager2 import (
        PiezoconceptZManager2)
    rs232 = MagicMock()
    rs232.query.return_value = 'ok'
    manager = PiezoconceptZManager2(
        _positioner('PiezoconceptZManager2', axes=('Z',), rs232device='p', range_um=300),
        'Z', rs232sManager={'p': rs232})
    assert manager.rangeUm == [0, 300]


def test_smaract_gets_the_new_hold_time_and_lookup_names_from_old_ones():
    # The manager needs the vendor DLL to import; the info is what it reads.
    info = _positioner('SmarACTPositionerManager', holdTime=5, axis_lookup_table={'X': 1})
    assert info.managerProperties == {'holdTimeMs': 5, 'axisLookupTable': {'X': 1}}


def test_bsc203_reads_the_old_home_name(monkeypatch):
    from imswitch.imcontrol.model.managers.positioners.BSC203StageManager import BSC203StageManager
    seen = {}

    class Dev:
        status_ = [[{'homed': True, 'position': 0, 'msg': 'ok'}]] * 3

        def __getattr__(self, name):
            return lambda *a, **k: None

    def create(self, port, home):
        seen['home'] = home
        return Dev()
    monkeypatch.setattr(BSC203StageManager, '_createDevice', create)
    try:
        BSC203StageManager(_positioner('BSC203StageManager', home=True), 'BSC')
    except Exception:
        pass                                           # only the value handed on matters
    assert seen['home'] is True


def test_pi_stage_and_serial_dac_old_names_are_renamed_by_the_info():
    pi = _positioner('PIStageManager', axes=('X',), device='C-663.11',
                     runtime_timeout_ms=750, usb_description='usb')
    assert pi.managerProperties['runtimeTimeoutMs'] == 750
    assert pi.managerProperties['usbDescription'] == 'usb'
    dac = _positioner('SerialDacZManager', axes=('Z',), volts_per_um=0.01, min_voltage=-1.0)
    assert dac.managerProperties['voltsPerUm'] == 0.01
    assert dac.managerProperties['minVolt'] == -1.0
