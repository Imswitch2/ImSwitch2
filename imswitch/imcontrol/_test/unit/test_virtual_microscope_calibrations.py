"""Laser power calibrations and the virtual microscope.

The shipped demo setups' mock lasers carry simulated power calibrations
(``calibrationId``; records in the calibration store, shipped in
``user_defaults/calibrations``). The virtual microscope reads a setting as the
power it gives -- from the manager when it runs on the calibration, else from
the record the id names -- and STED takes its powers from them.
"""
import json
from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.imcontrol.model.virtual_microscope.illumination import (
    LaserCalibration, LaserStates, find_calibration, laser_part, parse_lasers,
)
from imswitch.imcontrol.model.virtual_microscope.pointscan import (
    PointScanOptics, PointScanSignal,
)
from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
from .test_virtual_microscope_camera import SETUPS

SHIPPED = {'sim-640exc-sted-demo': 20e-6, 'sim-775sted-sted-demo': 0.35,
           'sim-405on-monalisa-demo': 2000 * (40e-4) ** 2, 'sim-488off-monalisa-demo': 5000 * (40e-4) ** 2,
           'sim-488exc-monalisa-demo': 2400 * (40e-4) ** 2}


def _record(cid, table, unit='mW'):
    return {'schema': 'imswitch.calibration', 'id': cid, 'kind': 'laser_power',
            'input': {'quantity': 'drive', 'unit': 'V'},
            'output': {'quantity': 'optical power', 'unit': unit},
            'data': {'columns': ['drive_V', f'power_{unit}'], 'table': table}}


class _Attributes(dict):
    def __getitem__(self, key):
        return dict.__getitem__(self, key[1:])


def _manager(**props):
    return SimpleNamespace(isBinary=False, valueRangeMin=0.0, valueRangeMax=5.0,
                           usesCalibrationLookup=lambda: False, wavelength=775,
                           getProperty=lambda key, default=None: props.get(key, default))


def test_the_shipped_calibrations_are_found_and_give_their_power():
    for cid, watts in SHIPPED.items():
        calibration = find_calibration(cid)
        assert calibration is not None, cid
        assert calibration.max_power_w == pytest.approx(watts, rel=1e-6)
        assert calibration.drive_range == (0.0, 5.0)
    assert find_calibration('no-such-calibration') is None


def test_the_demo_setups_name_their_lasers_calibrations():
    for setup, lasers in (('point_scanning/sted_mock_setup.json', ('640 (EXC)', '775 (STED)')),
                          ('monalisa/simple_monalisa_mock_scan_setup.json',
                           ('405 (ON)', '488 (OFF)', '488 (EXC)'))):
        data = json.loads((SETUPS / 'mock' / setup).read_text(encoding='utf-8'))
        for name in lasers:
            cid = data['lasers'][name]['managerProperties']['calibrationId']
            assert cid in SHIPPED and find_calibration(cid) is not None


def test_a_setting_is_read_as_the_power_it_gives():
    """A calibration that is not linear: the power grows as the drive squared."""
    drive = np.linspace(0, 5, 11)
    calibration = LaserCalibration.from_record(_record('square', [[d, 4 * d * d] for d in drive]))
    assert calibration.max_power_w == pytest.approx(0.1)
    laser, = parse_lasers(['775'], 'depletion')
    states = LaserStates(_Attributes({('775', 'Enabled'): True, ('775', 'Value'): 2.5}),
                         {'775': _manager()})
    states.calibration = lambda name: calibration
    # As set (the manager on raw volts): 2.5 V gives a quarter of the power.
    assert laser_part({}, laser, 1, True, states)[0] == pytest.approx(0.25)
    # A scan's power waveform, in volts, likewise.
    waveform = {'scanSignalsDict': {'775': np.array([1.0, 2.5, 5.0])}}
    assert laser_part(waveform, laser, 3, True, states) == pytest.approx([0.04, 0.25, 1.0])
    # A manager that runs on the calibration is set in percent of the power.
    applied = LaserCalibration.from_record(_record('square', [[d, 4 * d * d] for d in drive]),
                                           applied=True)
    percent = LaserStates(_Attributes({('775', 'Enabled'): True, ('775', 'Value'): 25.0}),
                          {'775': SimpleNamespace(isBinary=False, usesCalibrationLookup=lambda: True,
                                                  wavelength=775)})
    percent.calibration = lambda name: applied
    assert laser_part({}, laser, 1, True, percent)[0] == pytest.approx(0.25)


def test_the_calibration_comes_from_the_manager_or_from_the_store():
    states = LaserStates(None, {'775': _manager(calibrationId='sim-775sted-sted-demo'),
                                'raw': _manager(calibrationId='raw'), 'none': _manager()})
    assert states.calibration('775').max_power_w == pytest.approx(0.35)
    assert states.calibration('raw') is None and states.calibration('none') is None
    # A manager that applies one (a calibration-aware ImSwitch) hands it over.
    record = SimpleNamespace(to_dict=lambda: _record('loaded', [[0, 0], [5, 100]]))
    loaded = SimpleNamespace(isBinary=False, powerCalibration=SimpleNamespace(record=record))
    calibration = LaserStates(None, {'775': loaded}).calibration('775')
    assert calibration.applied and calibration.max_power_w == pytest.approx(0.1)


def test_sted_takes_its_power_from_the_calibration():
    """A STED laser calibrated to 175 mW at full range depletes half as hard
    as the block's 350 mW assumption, and the log names the calibration."""
    block = {'axes': {'X': 1.0, 'Y': 1.0}, 'preset': 'resolution', 'modality': 'sted',
             'excitation': ['640'], 'depletion': ['775'], 'stedBleaching': False}
    calibration = LaserCalibration.from_record(_record('half', [[0, 0], [5, 175]]))
    states = LaserStates(_Attributes({('775', 'Enabled'): True, ('775', 'Value'): 5.0,
                                      ('640', 'Enabled'): True, ('640', 'Value'): 5.0}),
                         {'775': _manager(), '640': _manager()})
    states.calibration = lambda name: calibration if name == '775' else None
    signals = {'scanSignalsDict': {'X': np.zeros(4), 'Y': np.zeros(4)}}
    signal = PointScanSignal(MockSample.from_property(block), PointScanOptics.from_property(block),
                             signals, 1, 1e5, states=states)
    assert signal._depletion == pytest.approx([0.5] * 4)
    text = signal.describe()
    assert '775 175 mW (100% of 175 mW, calibration half)' in text
    assert '640 20 uW (100% of 20 uW, mockSample excitationPowerUw)' in text


def test_the_sted_demo_reads_its_lasers_calibrations_in_the_running_stack(qtbot):
    from .test_simple_point_scan_controller import Rig
    rig = Rig((SETUPS / 'mock' / 'point_scanning' / 'sted_mock_setup.json').read_text())
    try:
        states = LaserStates(None, rig.master.lasersManager)
        assert states.calibration('775 (STED)').id == 'sim-775sted-sted-demo'
        assert states.calibration('640 (EXC)').max_power_w == pytest.approx(20e-6)
    finally:
        rig.close()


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
