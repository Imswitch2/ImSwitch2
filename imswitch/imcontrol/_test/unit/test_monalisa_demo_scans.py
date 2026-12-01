"""The MoNaLISA demo's scans: the shipped ``imcontrol_scans`` files (where the
scan panel's Load opens) load into the demo setup, on its Simple and Advanced
pages, as the scan the demo opens with (RESOLFT) and its confocal mode."""
import json

import pytest
from qtpy import QtTest

from .test_scan_cloak_contract import CloakRig

SCANS = 'imswitch/_data/user_defaults/imcontrol_scans/'


@pytest.fixture
def rig(qtbot):
    rig = CloakRig('SimpleMoNaLISA')
    yield rig
    rig.close()


def _parameters(state):
    return state['analogParameterDict'], state['digitalParameterDict']


def test_the_resolft_scan_is_the_one_the_demo_opens_with(rig):
    with open(SCANS + 'monalisa_demo_resolft.json', encoding='utf-8') as handle:
        shipped = json.load(handle)
    assert _parameters(shipped) == _parameters(rig.scan.getComponentState())


def test_the_demo_scans_at_the_laser_widgets_powers(rig):
    """The demo's lasers are set as a MoNaLISA's are, in the Laser widget
    (simpleMoNaLISA laserPower: widget): the scan switches them but drives
    no laser's power -- it drove every one at full range, whatever the
    Laser widget said (reported 2026-12-01)."""
    from imswitch.imcontrol.model.laser_power import LaserScanPowerControl
    state = rig.scan.getComponentState()
    digital = state['digitalParameterDict']
    assert not any(digital['linestep_power_enabled'].values())
    states = rig.scan._laserScanStateFromParameters(digital)
    for name in ('405 (ON)', '488 (OFF)', '488 (EXC)'):
        assert states[name].active_for_scan
        assert states[name].power_control is LaserScanPowerControl.DIRECT


def test_the_demo_keeps_live_and_scan_powers_apart(rig):
    """Separated Live/Scan powers: Live screens the sample at the Laser
    widget's Live powers and an acquisition runs at its Scan powers -- with
    one coupled power the Simple page's Live is off, and every scan ran at
    whatever the live view was last set to (reported 2026-12-01)."""
    from imswitch.imcontrol.model.laser_power import LaserPowerMode, laserPowerModeFromSetup
    assert laserPowerModeFromSetup(rig.setup) is LaserPowerMode.SEPARATED
    assert rig.view.screeningButton.isEnabled()


def test_by_default_a_simple_monalisa_scan_drives_its_lasers_at_full_range():
    from imswitch.imcontrol.model.simple_monalisa_scan import (
        MoNaLISALimits, default_plan, plan_to_dicts,
    )
    from imswitch.imcontrol.view import ViewSetupInfo
    setup = ViewSetupInfo.from_json(open(
        'imswitch/_data/user_defaults/imcontrol_setups/mock/monalisa/'
        'simple_monalisa_mock_scan_setup.json').read())
    assert MoNaLISALimits.from_setup(setup).laser_power == 'widget'
    import dataclasses
    plain = {k: v for k, v in setup.scan.simpleMoNaLISA.items() if k != 'laserPower'}
    setup = dataclasses.replace(setup, scan=dataclasses.replace(setup.scan, simpleMoNaLISA=plain))
    limits = MoNaLISALimits.from_setup(setup)
    assert limits.laser_power == 'full'
    _, digital = plan_to_dicts(default_plan(limits), limits)
    assert all(digital['linestep_power_enabled'].values())


@pytest.mark.parametrize('page', ['simple', 'advanced'])
def test_the_shipped_scans_load_on_either_page(rig, page):
    rig.scan.setScanPage(page)
    expected = {
        'confocal': ['405 (ON)', '488 (EXC)', 'Camera'],
        'resolft': ['488 (OFF)', '405 (ON)', '488 (EXC)', 'Camera'],
    }
    for mode, devices in expected.items():
        rig.scan.loadScanParamsFromFile(SCANS + f'monalisa_demo_{mode}.json')
        QtTest.QTest.qWait(50)
        state = rig.scan.getComponentState()
        assert state['cloak']['monalisa']['modeId'] == mode
        assert state['digitalParameterDict']['target_device'] == devices
        analog = state['analogParameterDict']
        assert analog['scan_dim_target_device'][:2] == ['X', 'Y']
        assert analog['axis_length'][:2] == [0.72, 0.72]          # one lattice period
        assert rig.scan.cloakOwnsBackend()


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
