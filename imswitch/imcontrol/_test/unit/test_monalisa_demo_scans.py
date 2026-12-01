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
