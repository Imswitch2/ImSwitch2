"""Driver for test_transform_demo_setups (run in a subprocess, see there).

Boots the real ImControl offscreen on the shipped etSTED demo
(``etsted_advanced_mock_setup``: a 512 px camera at 50 nm/px and the APD
point scan, both imaging the virtual ``vimentin_beads`` sample), snaps the
camera to HDF5 and records one 20 x 20 µm Advanced scan of the APD to HDF5.
Prints ``FILES <json>``.
"""
import json
import os
import sys
import traceback

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('MPLBACKEND', 'Agg')

from imswitch.imcontrol._test.unit import _replay_e2e_driver as driver  # noqa: E402
from imswitch.imcontrol._test.unit._bead_recording_driver import _wait_for_file  # noqa: E402


def main(out):
    setup = driver.loadSetup('etsted_advanced_mock_setup')
    setup.get('scan', {}).pop('cloak', None)
    _, controller = driver.boot(setup, 'etsted_advanced_mock_setup.json')
    lasers = controller.controllers['Laser']
    for name in ('488 (EXC)', '640 (EXC)'):
        lasers.setLaserValue(name, 1.0)
        lasers.setLaserActive(name, True)
    files = {'camera_h5': driver.snap(controller, os.path.join(out, 'cam_h5'), 'HDF5')}
    scan = controller.controllers['Scan']
    params = scan.getScanParameters()
    analog = params['analogParameterDict']
    analog['axis_length'] = [20.0, 20.0] + list(analog['axis_length'][2:])
    analog['axis_step_size'] = [0.1, 0.1] + list(analog['axis_step_size'][2:])
    analog['axis_centerpos'] = [0.0, 0.0] + list(analog['axis_centerpos'][2:])
    scan.setScanParameters(params)
    rec = controller.controllers['Recording']
    rec.setDetectorToRecord('APD')
    folder = os.path.join(out, 'apd_hdf5')
    rec.setRecFolder(folder)
    rec.setRecFileFormat('HDF5')
    rec.recScanOnce()
    rec.startRecording()
    files['apd_hdf5'] = _wait_for_file(rec, folder)
    print('FILES ' + json.dumps(files))


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except BaseException:
        sys.stderr.write(traceback.format_exc())
        raise
