"""Driver for test_etsted_demo (run in a subprocess, see there).

Boots the real ImControl offscreen on the shipped etSTED demo
(``etsted_advanced_mock_setup``: a widefield camera at 488 nm and a STED
APD at 640/775 nm on one virtual specimen, the vimentin cell with beads)
and does what its user does before arming the pipeline: snaps the camera
with 488 nm on (the beads) and records one Advanced scan of the APD with
640 nm on and the STED laser off (the confocal overview: the cell and the
beads), both to HDF5. Prints ``FILES <json>``.
"""
import json
import os
import sys
import traceback

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('MPLBACKEND', 'Agg')

from imswitch.imcontrol._test.unit import _replay_e2e_driver as driver  # noqa: E402
from imswitch.imcontrol._test.unit._bead_recording_driver import _wait_for_file  # noqa: E402

#: The confocal overview: the camera's 25.6 um field, X fast, at 0.1 um.
SCAN = {'axis_length': [25.6, 25.6, 1.0], 'axis_step_size': [0.1, 0.1, 1.0],
        'axis_centerpos': [0.0, 0.0, 0.0]}


def main(out):
    setup = driver.loadSetup('etsted_advanced_mock_setup')
    _, controller = driver.boot(setup, 'etsted_advanced_mock_setup.json')
    lasers = controller.controllers['Laser']
    lasers.setLaserValue('488 (EXC)', 5.0)
    lasers.setLaserActive('488 (EXC)', True)
    files = {'camera': driver.snap(controller, os.path.join(out, 'camera'), 'HDF5')}
    lasers.setLaserActive('488 (EXC)', False)
    lasers.setLaserValue('640 (EXC)', 50.0)     # % of its calibrated power
    lasers.setLaserActive('640 (EXC)', True)
    lasers.setLaserActive('775 (STED)', False)
    scan = controller.controllers['Scan']
    params = scan.getScanParameters()
    opened = params['digitalParameterDict']
    files['opened_with'] = {
        'axis_length': params['analogParameterDict']['axis_length'][:2],
        'axis_step_size': params['analogParameterDict']['axis_step_size'][:2],
        'lines_on': sorted(n for n, on in (opened.get('linestep_enable') or {}).items() if any(on)),
    }
    params['analogParameterDict'].update({k: list(v) for k, v in SCAN.items()})
    # The overview reads the lasers as set (no laser lines in the scan).
    digital = params['digitalParameterDict']
    for key in ('pulse_starts_s', 'pulse_ends_s'):
        for name in list(digital.get(key) or {}):
            digital[key][name] = [[] for _ in digital[key][name]]
    scan.setScanParameters(params)
    rec = controller.controllers['Recording']
    rec.setDetectorToRecord('APD')
    folder = os.path.join(out, 'confocal')
    rec.setRecFolder(folder)
    rec.setRecFileFormat('HDF5')
    rec.recScanOnce()
    rec.startRecording()
    files['confocal'] = _wait_for_file(rec, folder)
    print('FILES ' + json.dumps(files))


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except BaseException:
        sys.stderr.write(traceback.format_exc())
        raise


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
