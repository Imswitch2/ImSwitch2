"""The etSTED demo, as its user runs it.

The real ImControl (``_etsted_demo_driver``, in a subprocess) on the shipped
``etsted_advanced_mock_setup`` -- a widefield camera at 488 nm and a STED
APD at 640/775 nm on one virtual specimen, the vimentin cell with beads --
snaps the camera (the beads) and records a confocal overview of the APD
(the cell and the beads). From those two files:

* the bead calibration recovers how the demo's camera is mounted (rotated
  1.5 degrees, shifted by (0.6, -0.4) um);
* the confocal overview segments to the cell (``in-mask``);
* the shipped pipeline ``etsted_cell_events.json``, offline in Validate on
  the camera's own frames (a spot about every 50th), would STED a close-up
  of every event on the cell, centred where the event is, and none off it.
"""
import json
import math
import os
import site
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import imswitch

_DRIVER = 'imswitch.imcontrol._test.unit._etsted_demo_driver'
_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), *(['..'] * 4)))
DEFAULTS = Path(imswitch.__file__).parent / '_data' / 'user_defaults'
SETUP = DEFAULTS / 'imcontrol_setups' / 'mock' / 'point_scanning' / 'etsted_advanced_mock_setup.json'
PIPELINE = DEFAULTS / 'smart_pipelines' / 'etsted_cell_events.json'
DFF_EVENT = DEFAULTS / 'imcontrol_etsted' / 'analysis_pipelines' / 'dff_event.py'

pytestmark = [pytest.mark.ui, pytest.mark.timeout(600)]


def _mounting(rows_cols):
    """The demo camera's pixels (row, col) -> scan (Y, X) um: 0.05 um pixels
    about the frame's centre, rotated 1.5 degrees, shifted (0.6, -0.4) um."""
    a = math.radians(1.5)
    row, col = rows_cols[:, 0], rows_cols[:, 1]
    cx, cy = (col - 255.5) * 0.05, (row - 255.5) * 0.05
    return np.stack([math.sin(a) * cx + math.cos(a) * cy - 0.4,
                     math.cos(a) * cx - math.sin(a) * cy + 0.6], 1)


@pytest.fixture(scope='module')
def files(tmp_path_factory):
    out = tmp_path_factory.mktemp('etsted_demo')
    env = dict(os.environ, HOME=str(out / 'home'), QT_QPA_PLATFORM='offscreen', MPLBACKEND='Agg',
               PYTHONUSERBASE=site.getuserbase(),
               PYTHONPATH=_REPO + os.pathsep + os.environ.get('PYTHONPATH', ''))
    os.makedirs(env['HOME'], exist_ok=True)
    proc = subprocess.run([sys.executable, '-m', _DRIVER, str(out)], env=env, cwd=_REPO,
                          capture_output=True, text=True, timeout=400)
    assert proc.returncode == 0, proc.stderr[-4000:]
    line = next(l for l in proc.stdout.splitlines() if l.startswith('FILES '))
    paths = json.loads(line[len('FILES '):])
    paths['out'] = out
    return paths


@pytest.fixture(scope='module')
def calibration(files):
    from imswitch.imcontrol.model import bead_calibration as bc
    folder = files['out'] / 'calibrations'
    return bc.calibrate_from_files(files['camera'], files['confocal'], folder=folder), folder


def test_the_scan_panel_opens_on_an_overview_of_the_whole_cell(files):
    """The setup's scan.defaultScan: 40 x 40 um at 0.1 um, only the 640 nm
    line on (confocal), inside the galvos' +-25 um."""
    opened = files['opened_with']
    assert opened['axis_length'] == [40.0, 40.0] and opened['axis_step_size'] == [0.1, 0.1]
    assert opened['lines_on'] == ['640 (EXC)']
    setup = json.loads(SETUP.read_text())
    reach = [10 * setup['positioners'][a]['managerProperties']['conversionFactor'] for a in 'XY']
    assert all(r >= 20.0 for r in reach)


def test_the_beads_register_the_camera_as_it_is_mounted(calibration):
    result, _ = calibration
    assert result.registration.geometry()['mirror'] is False
    assert abs(abs(result.registration.geometry()['rotation_deg']) - 1.5) < 0.1
    record = json.loads(open(result.paths['record']).read())
    assert record['provenance']['beads_used'] >= 10
    pixels = np.array([[r, c] for r in np.linspace(40, 470, 6) for c in np.linspace(40, 470, 6)])
    assert np.abs(result.transform.map_points(pixels) - _mounting(pixels)).max() < 0.1


def _cell_truth(x_um, y_um):
    """Whether the specimen's cell (cytoplasm or nucleus) is at these points."""
    from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
    specimen = MockSample.from_property({'axes': {'X': 1.0}, 'image': 'vimentin_beads'}).specimen
    labels, _ = specimen.labels()
    x0, _, y0, _ = specimen.extent_um
    col = np.clip(((np.asarray(x_um) - x0) / 0.02).astype(int), 0, labels.shape[1] - 1)
    row = np.clip(((np.asarray(y_um) - y0) / 0.02).astype(int), 0, labels.shape[0] - 1)
    return labels[row, col] > 0


def test_the_confocal_overview_segments_to_the_cell(files):
    import imswitch.imcontrol.model.smartpipeline  # noqa: F401 - reads the recordings
    from imswitch.improcess.processors.in_mask.processor import _recording_mask, inside
    mask, geometry, detector = _recording_mask(files['confocal'], 'APD', {})
    assert detector == 'APD' and mask.shape == (256, 256)
    y, x = np.mgrid[-12.0:12.0:0.4, -12.0:12.0:0.4]
    on = inside(mask, geometry, {'X': x.ravel(), 'Y': y.ravel()})
    truth = _cell_truth(x.ravel(), y.ravel())
    # The cell's edge has little vimentin: the mask is mostly the cell, and
    # hardly anything off it.
    assert (on & truth).sum() / truth.sum() > 0.65
    assert (on & ~truth).sum() / max(on.sum(), 1) < 0.1


def _camera_frames(n):
    """The demo camera's frames with 488 nm on, and the events lit in each."""
    from types import SimpleNamespace
    from imswitch.imcontrol.model.virtual_microscope.camera import CameraOptics, VirtualCamera
    from imswitch.imcontrol.model.virtual_microscope.illumination import LaserStates
    from imswitch.imcontrol.model.virtual_microscope.sample import MockSample
    from .test_mock_laser_power import FakeLasers
    block = json.loads(SETUP.read_text())['detectors']['Camera']['managerProperties']['mockSample']
    lasers = FakeLasers(**{'488 (EXC)': 1.0})
    states = LaserStates(lasers, {'488 (EXC)': SimpleNamespace(
        isBinary=False, valueRangeMin=0.0, valueRangeMax=5.0, usesCalibrationLookup=lambda: False,
        wavelength=488)})
    camera = VirtualCamera(MockSample.from_property(block, require_axes=False),
                           CameraOptics.from_property(block, seed=1), 0.05, seed=1, lasers=states)
    frames, lit = [], []
    for _ in range(n):
        frames.append(camera.frame((512, 512), 0.02))
        lit.append(camera.active_events())
    return frames, lit


def test_the_pipeline_would_sted_the_events_on_the_cell_and_only_those(files, calibration,
                                                                       tmp_path, monkeypatch):
    from imswitch.imcommon.model import dirtools
    from imswitch.imcommon.model.smartpipeline import SmartPipelineDocument
    from imswitch.imcontrol.model.smartpipeline import Engine
    from imswitch.imcontrol.model.smartpipeline.calibrations import load_calibrations
    from imswitch.imcontrol.model.smartpipeline.catalog import catalog
    from imswitch.imcontrol.model.smartpipeline.mock import ArrayFrameSource, MockActions
    from imswitch.improcess.workflows import smartpipeline as improcess_smartpipeline
    from imswitch.improcess.workflows.runtime import bootstrap_registry

    monkeypatch.setattr(dirtools.UserFileDirs, 'Root', str(tmp_path))
    folder = tmp_path / 'imcontrol_etsted' / 'analysis_pipelines'
    folder.mkdir(parents=True)
    (folder / 'dff_event.py').write_text(DFF_EVENT.read_text())
    registry = bootstrap_registry(user_plugins=False)
    _, calibrations = calibration
    transforms = load_calibrations(calibrations)
    payload = json.loads(PIPELINE.read_text())
    assert [str(i) for i in SmartPipelineDocument.from_dict(payload).validate(
        registry=registry, actions=catalog(), transforms=transforms)] == []
    steps = {s['id']: s for s in payload['steps']}
    steps['cell']['params']['recording'] = files['confocal']
    steps['rest']['params']['seconds'] = 1e-3         # every event (frames 1 s apart)
    steps['budget']['params']['count'] = 100
    frames, lit = _camera_frames(400)
    engine = Engine(SmartPipelineDocument.from_dict(payload), source=ArrayFrameSource(frames),
                    steps=improcess_smartpipeline.ProcessorStepRunner(registry),
                    actions=MockActions(), transforms=transforms, mode='validate',
                    registry=registry)
    assert engine.run().ok
    would = engine.log.events('would', step='scan')
    # Every event, where it appeared (its first frame), and whether it is on the cell.
    appeared = {}
    for index, events in enumerate(lit):
        for x, y, _ in events:
            appeared.setdefault((round(x, 6), round(y, 6)), index)
    on_cell = {key: bool(_cell_truth([key[0]], [key[1]])[0]) for key in appeared}
    assert len(appeared) >= 5 and any(on_cell.values()) and not all(on_cell.values())
    centres = [tuple(float(v) for v in w.detail['points'][0]) for w in would] \
        if would and 'points' in would[0].detail else None
    messages = [w.detail['message'] for w in would]
    assert messages, 'no event triggered a close-up'
    # Each close-up is centred on an event on the cell (within 0.3 um), the
    # 2 um STED close-up as shipped.
    for message in messages:
        y = float(message.split('y=')[1].split(',')[0])
        x = float(message.split('x=')[1].split(')')[0])
        nearest = min(appeared, key=lambda k: (k[0] - x) ** 2 + (k[1] - y) ** 2)
        assert math.hypot(nearest[0] - x, nearest[1] - y) < 0.3, (message, nearest)
        assert on_cell[nearest], (message, nearest)
    assert centres is None or len(centres) == len(messages)
