"""Widefield demo: a recorded stack with a stage step is registered by two of the
shipped example workflows (``examples/improcess_workflows``), run from ImProcess's
Workflows menu over the recording file -- one run of the real program.

The stage step is the ground truth, as in the widefield story: 0.3 um at 0.03 um
per pixel is a 10 px jump of the virtual cell. The workflows (a fold against the
running reference and a map against frame 0) have to take it out of the saved
stack, keep the frame count, the T axis and the pixel size, and leave the frames
before the step as they were.
"""
import os

import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

STEP_UM = 0.3
EXAMPLES = os.path.join(os.path.dirname(__file__), '..', '..', '..', 'examples', 'improcess_workflows')

SCRIPT = '''
import os
import h5py
import numpy as np
import tifffile
from imswitch.testing.improcess import ImProcess
from imswitch.testing._test._acquire_then_process import correlation, newestRecording

CAMERA, STAGE, STEP_UM = 'Camera', 'Stage XY', %(step)r
EXAMPLES = %(examples)r

# -- acquire: a stack with a step of the stage in it ---------------------------
signals = api.imcontrol.signals()
api.imcontrol.setLaserActive('640', True)
api.imcontrol.setLaserValue('640', 5)
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 50)         # ms
api.imcontrol.setRecFileFormat('HDF5')
api.imcontrol.setDetectorToRecord(CAMERA)
api.imcontrol.setRecModeUntilStop()
api.imcontrol.setRecFilename('cell')
callAndWaitForSignal(signals.recordingStarted, api.imcontrol.startRecording, timeout=30)
sleep(0.6)
api.imcontrol.movePositioner(STAGE, 'X', STEP_UM)
sleep(0.8)
callAndWaitForSignal(signals.recordingEnded, api.imcontrol.stopRecording, timeout=60)
api.imcontrol.setLaserActive('640', False)
path = newestRecording(api, 'cell', CAMERA)
with h5py.File(path, 'r') as file:
    raw = file[CAMERA + '/data'][...]

# -- process: the Workflows menu, over the recording file -----------------------
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
core = (slice(50, -50), slice(50, -50))
report = {}
for name, yaml, saved in (('fold', 'drift_running_reference_fold.yaml', 'registered_fold'),
                          ('map', 'drift_against_first_frame_map.yaml', 'registered_map')):
    out = os.path.join(rig.folder, 'out_' + name)
    made = ip.runWorkflow(os.path.join(EXAMPLES, yaml), files=[path], outDir=out)
    files = sorted(os.listdir(out))
    stack = tifffile.imread(os.path.join(out, files[0]))
    report[name] = dict(
        made=made, files=files, shape=list(stack.shape), status=ip.status()['statusBar'],
        firstIsRaw=correlation(stack[0][core], raw[0][core]),
        lastVsFirst=correlation(stack[-1][core], raw[0][core]),
        worstVsFirst=min(correlation(frame[core], raw[0][core]) for frame in stack),
    )
rig.screenshot('workflow')
rig.report(
    path=path, frames=int(raw.shape[0]), workflows=report,
    rawLastVsFirst=correlation(raw[-1][core], raw[0][core]),
    rawWorstVsFirst=min(correlation(frame[core], raw[0][core]) for frame in raw),
    darkLevel=float(np.percentile(raw[0], 5)), bright=float(np.percentile(raw[0], 99.9)),
)
''' % {'step': STEP_UM, 'examples': os.path.abspath(EXAMPLES)}


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('workflow'), demo='widefield')


def test_the_recording_has_the_step_and_the_cell(r):
    assert r['frames'] >= 8
    assert r['bright'] > 3 * r['darkLevel']
    # The step is in the raw stack: the last frames no longer look like the first.
    assert r['rawLastVsFirst'] < 0.9


@pytest.mark.parametrize('name, saved', [('fold', 'registered_fold'), ('map', 'registered_map')])
def test_a_shipped_drift_workflow_saves_a_registered_stack(r, name, saved):
    run = r['workflows'][name]
    assert run['status'].endswith('wrote 1 file(s)'), run['status']
    assert len(run['files']) == 1 and run['files'][0].startswith('cell_rec_Camera_' + saved)
    # Same frames, same field of view, in the saved file and in the results list.
    assert run['shape'] == [r['frames'], 1024, 1024]
    listed = [entry for entry in run['made'] if entry['name'].split(':')[1].startswith('registered.out')]
    assert len(listed) == 1
    assert listed[0]['shape'] == [r['frames'], 1024, 1024]
    assert listed[0]['axes'] == ['T', 'Y', 'X']
    assert listed[0]['scales'] == pytest.approx([1.0, 0.03, 0.03])
    assert listed[0]['unit'] == 'um'
    # The frames before the step are the camera's, and the step is gone from the rest.
    assert run['firstIsRaw'] > 0.99
    assert run['lastVsFirst'] > 0.97 > 0.9 > r['rawLastVsFirst']
    assert run['worstVsFirst'] > 0.95 > r['rawWorstVsFirst']
