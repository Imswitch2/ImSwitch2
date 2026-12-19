"""Widefield demo: record a camera stack while the stage steps, open it in
ImProcess, drift-correct it and project it -- one run of the real program.

The stage step is the ground truth: 0.3 um at 0.03 um per camera pixel is a
10 px jump of the virtual cell, which Drift Correction has to find from the
recorded pixels alone and which the corrected stack must no longer show.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

STEP_UM = 0.3

SCRIPT = '''
import h5py
import numpy as np
from imswitch.testing.improcess import ImProcess
from imswitch.testing._test._acquire_then_process import correlation, newestRecording

CAMERA, STAGE, STEP_UM = 'Camera', 'Stage XY', %(step)r

# -- acquire: ImControl, through the script API ------------------------------
signals = api.imcontrol.signals()
api.imcontrol.setLaserActive('640', True)
api.imcontrol.setLaserValue('640', 5)
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 50)        # ms
api.imcontrol.setRecFileFormat('HDF5')
api.imcontrol.setDetectorToRecord(CAMERA)
api.imcontrol.setRecModeUntilStop()
api.imcontrol.setRecFilename('cell')
callAndWaitForSignal(signals.recordingStarted, api.imcontrol.startRecording, timeout=30)
sleep(0.6)
api.imcontrol.movePositioner(STAGE, 'X', STEP_UM)                  # the "drift"
sleep(0.8)
callAndWaitForSignal(signals.recordingEnded, api.imcontrol.stopRecording, timeout=60)
api.imcontrol.setLaserActive('640', False)
pixelUm = api.imcontrol.getDetectorPixelSize(CAMERA)              # [Z, Y, X]
path = newestRecording(api, 'cell', CAMERA)
with h5py.File(path, 'r') as file:
    raw = file[CAMERA + '/data'][...]

# -- process: the ImProcess window --------------------------------------------
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
ip.selectReconstructor('view-only')
current = ip.open(path)
stack = ip.result()
shown = ip.viewerLayers()
sameAsFile = bool(np.array_equal(ip.data(), raw))

corrected = ip.runProcessor('drift-correct', {'Correction mode': 'reference',
                                              'Upsample factor': 10})[0]
drift = ip.attribute('drift_xy')                                   # (dy, dx) per frame, px
fixed = ip.data()
mean = ip.runProcessor('projection', {'Mode': 'mean'})[0]
meanImage = ip.data()
layers = ip.viewerLayers()
rig.screenshot('widefield_processed')

moved = np.abs(drift[:, 1]) > 5                                    # frames after the step
rig.report(
    path=path, pixelUm=pixelUm, current=current, stack=stack, shown=shown,
    sameAsFile=sameAsFile, corrected=corrected, mean=mean, layers=layers,
    viewerAxes=ip.viewerAxes(), frames=int(raw.shape[0]),
    framesAfterStep=int(moved.sum()), firstMovedFrame=int(np.argmax(moved)),
    dxAfter=float(np.median(drift[moved, 1])) if moved.any() else 0.0,
    dyAfter=float(np.median(drift[moved, 0])) if moved.any() else 0.0,
    # The frame just before the step can be exposed while the stage moves;
    # it is neither before nor after. The whole curve goes into the report.
    driftBefore=float(np.abs(drift[:max(1, int(np.argmax(moved)) - 1)]).max()),
    drift=drift.tolist(),
    # The cell is there: bright structure well above the camera's dark level.
    darkLevel=float(np.percentile(raw[0], 5)), bright=float(np.percentile(raw[0], 99.9)),
    # The step is in the raw stack and gone from the corrected one.
    rawLastVsFirst=correlation(raw[-1], raw[0]),
    fixedLastVsFirst=correlation(fixed[-1][50:-50, 50:-50], raw[0][50:-50, 50:-50]),
    meanVsFirst=correlation(meanImage[50:-50, 50:-50], raw[0][50:-50, 50:-50]),
)
''' % {'step': STEP_UM}


def test_a_recorded_stack_is_drift_corrected_by_the_stage_step_it_was_given(tmp_path):
    r = story(SCRIPT, tmp_path, demo='widefield')

    # The recording, as ImProcess reads it: axes and scales from the acquisition metadata.
    assert r['frames'] >= 8
    assert r['current']['dataset'] == 'Camera'
    assert r['current']['shape'] == [r['frames'], 1024, 1024]
    assert r['current']['axes'] == ['T', 'Y', 'X']
    assert r['pixelUm'][1:] == [0.03, 0.03]
    assert r['current']['scales'][1:] == pytest.approx([0.03, 0.03])
    assert r['current']['unit'] == 'um'

    # View only shows it untouched, in the viewer, at the physical scale.
    assert r['stack']['type'] == 'ViewOnlyResult' and r['stack']['kind'] == 'image'
    assert r['stack']['shape'] == r['current']['shape']
    assert r['stack']['axes'] == ['T', 'Y', 'X']
    assert r['sameAsFile']
    assert len(r['shown']) == 1 and r['shown'][0]['type'] == 'Image'
    assert r['shown'][0]['shape'] == r['current']['shape']
    assert r['shown'][0]['scale'][1:] == pytest.approx([0.03, 0.03])

    # The virtual cell is in the frames.
    assert r['bright'] > 3 * r['darkLevel']

    # Drift Correction finds the stage step: 0.3 um / 0.03 um per px = 10 px along X only.
    expected = STEP_UM / 0.03
    assert 2 <= r['framesAfterStep'] < r['frames']
    assert r['firstMovedFrame'] == r['frames'] - r['framesAfterStep']
    assert abs(r['dxAfter']) == pytest.approx(expected, abs=1.0)
    assert abs(r['dyAfter']) < 0.5
    # Still frames register within registration noise: on CI's Xvfb runners single
    # frames reached 0.5 px (in y, where nothing moves). The step itself is > 5 px.
    assert r['driftBefore'] < 1.0, (r['firstMovedFrame'], r['drift'])
    assert r['corrected']['type'] == 'DriftCorrectedResult'
    assert r['corrected']['shape'] == r['current']['shape']
    assert r['corrected']['axes'] == ['T', 'Y', 'X']
    assert r['corrected']['scales'][1:] == pytest.approx([0.03, 0.03])
    assert r['corrected']['unit'] == 'um'
    # Measured: 0.82 with the step in, 0.99 with it taken out.
    assert r['rawLastVsFirst'] < 0.9 < 0.97 < r['fixedLastVsFirst']

    # The chained projection drops T, keeps the pixel size, and is sharp.
    assert r['mean']['type'] == 'ProjectionResult'
    assert r['mean']['shape'] == [1024, 1024] and r['mean']['axes'] == ['Y', 'X']
    assert r['mean']['scales'] == pytest.approx([0.03, 0.03]) and r['mean']['unit'] == 'um'
    assert r['meanVsFirst'] > 0.97
    assert r['viewerAxes'] == ['Y', 'X']
    assert [layer['shape'] for layer in r['layers'] if layer['visible']] == [[1024, 1024]]
