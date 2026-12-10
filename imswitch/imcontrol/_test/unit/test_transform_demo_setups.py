"""The camera <-> scan calibration on the etSTED demo, driven headlessly:
the real ImControl records a camera snap and an APD scan of the demo's
bead sample (``_etsted_bead_recording_driver``), the bead calibration fits
them in either file order to the identical record, a camera pixel mapped to
scan µm and back returns the pixel, and the fit recovers the demo's camera
geometry (1.5° rotation, 50 nm per pixel); each bead's camera position
predicts its scan position within the fit residual."""
import json
import os
import site
import subprocess
import sys

import numpy as np
import pytest

from imswitch.imcontrol.model import bead_calibration as bc

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), *(['..'] * 4)))


@pytest.fixture(scope='module')
def etsted_files(tmp_path_factory):
    out = tmp_path_factory.mktemp('etsted_demo')
    env = dict(os.environ, HOME=str(out / 'home'), QT_QPA_PLATFORM='offscreen', MPLBACKEND='Agg',
               PYTHONUSERBASE=site.getuserbase(),
               PYTHONPATH=_REPO + os.pathsep + os.environ.get('PYTHONPATH', ''))
    os.makedirs(env['HOME'], exist_ok=True)
    proc = subprocess.run([sys.executable, '-m', 'imswitch.imcontrol._test.unit._etsted_bead_recording_driver',
                           str(out)], env=env, cwd=_REPO, capture_output=True, text=True, timeout=170)
    assert proc.returncode == 0, proc.stderr[-4000:]
    line = next(l for l in proc.stdout.splitlines() if l.startswith('FILES '))
    return json.loads(line[len('FILES '):])


def test_the_etsted_demo_calibrates_camera_and_scan_from_either_side(etsted_files):
    usual = bc.calibrate_from_files(etsted_files['camera_h5'], etsted_files['apd_hdf5'], save=False)
    swapped = bc.calibrate_from_files(etsted_files['apd_hdf5'], etsted_files['camera_h5'], save=False)
    record = usual.transform
    assert (record.source_frame, record.residuals.unit) == ('detector:Camera', 'um')
    np.testing.assert_allclose(swapped.transform.as_matrix(), record.as_matrix(), rtol=1e-9, atol=1e-12)
    # The demo's camera: 50 nm per pixel, rotated 1.5° (sign by the axis convention).
    linear = record.as_matrix()[:2, :2]
    assert np.sqrt(abs(np.linalg.det(linear))) == pytest.approx(0.05, rel=0.01)
    assert abs(np.degrees(np.arctan2(linear[1, 0], linear[0, 0]))) == pytest.approx(1.5, abs=0.2)
    # A camera pixel to scan µm and back.
    pixels = np.array([[256.0, 256.0], [100.0, 400.0]])
    um = record.map(pixels, from_frame='detector:Camera')
    np.testing.assert_allclose(record.map(um, from_frame='scanner:galvo'), pixels, atol=1e-9)
    # Each bead's camera position predicts its scan position within the fit residual.
    registration = usual.registration
    mapped = registration.fit.mapped_points
    assert len(mapped) >= 8 and record.residuals.max < 0.1     # µm
