"""Widefield demo: ImProcess reconstructs a camera timelapse *while ImControl is
still writing it* -- one run of the real program.

ImProcess's Directory watcher follows a recording folder: a recording that
appears in it is opened as a live source and streamed through the active
reconstructor (here View only, the pass-through) timepoint by timepoint.

What is known without the live path: the operator asked for 8 one-frame
timepoints 1.5 s apart, so the recording takes about 10 s and holds 8 distinct
frames. The live result must exist and be partly filled while the recording is
still running, fill up as timepoints are written (one list entry, updated in
place, not one entry per update), and when the recording is finished agree
frame by frame with the finished file, read independently with zarr and opened
offline in ImProcess.

Zarr, not HDF5: ImProcess refuses a second in-process HDF5 reader of a file
ImControl's writer still holds open (logged as an ERROR), so a same-process
live follow of an HDF5 recording is not possible by design.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

TIMEPOINTS = 8
INTERVAL_S = 1.5

SCRIPT = '''
import os
import time

import numpy as np
import zarr
from imswitch.testing.improcess import ImProcess
from imswitch.testing._test._acquire_then_process import correlation

CAMERA, TIMEPOINTS, INTERVAL = 'Camera', %(timepoints)d, %(interval)r


def filledTimepoints(data):
    """How many timepoints of a live buffer hold pixels (the rest is still zero)."""
    data = data.reshape(data.shape[0], -1)
    return int((data.max(axis=1) > 0).sum())


# -- the watcher follows ImControl's recording folder ---------------------------
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
ip.selectReconstructor('view-only')
folder = api.imcontrol.getRecFolder()
os.makedirs(folder, exist_ok=True)
ip.watch(folder)
watching = ip.isWatching()
resultsBefore = len(ip.results())

# -- acquire: a camera timelapse in one Zarr file ---------------------------------
mainWindow.setCurrentModule('imcontrol')
api.imcontrol.setLaserActive('640', True)
api.imcontrol.setLaserValue('640', 5)
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 50)         # ms
api.imcontrol.setRecFileFormat('Zarr')
api.imcontrol.setDetectorToRecord(CAMERA)
api.imcontrol.setRecModeCameraTimelapse(TIMEPOINTS, INTERVAL, True)
api.imcontrol.setRecFilename('lapse')
started = time.monotonic()
api.imcontrol.startRecording()

# -- watch the live result while the recording runs -------------------------------
samples = []   # (seconds, recording?, listed results, filled timepoints, shape)
while time.monotonic() - started < 60:
    sleep(0.25)
    recording = bool(api.imcontrol.isRecording())
    listed = ip.results()
    filled = shape = None
    if listed:
        live = ip.data()
        filled, shape = filledTimepoints(live), list(live.shape)
    samples.append((time.monotonic() - started, recording, len(listed), filled, shape))
    if not recording and filled == TIMEPOINTS:
        break
recordingEnded = next((t for t, rec, *_ in samples if not rec), None)
rig.screenshot('live_reconstruction')

# -- the live result as it stands, then offline from the finished file --------------
liveEntry = ip.result()
liveData = ip.data()
layers = ip.viewerLayers()
liveName = liveEntry['name']
watchStatus = ip.status()
ip.stopWatching()
ip.remove(liveName)
paths = [os.path.join(folder, name) for name in os.listdir(folder)]
path = paths[0]
store = zarr.open(path, mode='r')
raw = np.concatenate([np.asarray(store[f'scan{t}/' + CAMERA + '/data'][...])
                      for t in range(TIMEPOINTS)])
current = ip.open(path)
offline = ip.result()
offlineData = ip.data()

during = [s for s in samples if s[1] and s[3] is not None]
rig.report(
    watching=watching, resultsBefore=resultsBefore, files=[os.path.basename(p) for p in paths],
    rawShape=list(raw.shape), samples=[[round(t, 2), r, n, f] for t, r, n, f, _ in samples],
    recordingEnded=recordingEnded, firstResult=during[0][0] if during else None,
    filledDuring=[s[3] for s in during], listedDuring=sorted({s[2] for s in during}),
    shapesDuring=sorted({tuple(s[4]) for s in during}),
    liveEntry=liveEntry, liveShape=list(liveData.shape), liveFilled=filledTimepoints(liveData),
    watchStatus=watchStatus, current=current, offline=offline,
    liveVsRaw=[correlation(liveData[t, 0], raw[t]) for t in range(TIMEPOINTS)],
    liveEqualsRaw=bool(np.array_equal(liveData[:, 0], raw)),
    offlineEqualsRaw=bool(np.array_equal(offlineData, raw)),
    distinctFrames=bool(len({raw[t].tobytes() for t in range(len(raw))}) == len(raw)),
    litCell=float(np.percentile(raw[0], 99.9) / max(np.percentile(raw[0], 5), 1.0)),
    layers=layers,
)
''' % {'timepoints': TIMEPOINTS, 'interval': INTERVAL_S}


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('live'), demo='widefield')


def test_the_live_result_exists_and_grows_while_the_recording_is_still_running(r):
    assert r['watching'] and r['resultsBefore'] == 0
    assert r['files'] == ['lapse_rec_Camera.zarr']
    # 8 timepoints, 1.5 s apart: the recording runs most of 10 s.
    assert r['rawShape'] == [TIMEPOINTS, 1024, 1024]
    assert r['recordingEnded'] > (TIMEPOINTS - 1) * INTERVAL_S * 0.8

    # A result is listed before the recording ends, well before: the first timepoints
    # were not waited for to the end.
    assert r['firstResult'] is not None
    assert r['firstResult'] < r['recordingEnded'] - 3 * INTERVAL_S
    filled = r['filledDuring']
    assert len(filled) >= 8, 'sampled the live result while recording'
    # It is partly filled during the recording ...
    assert 1 <= filled[0] <= 2
    assert max(filled) < TIMEPOINTS
    # ... never loses what it has, and takes at least four distinct states on the way up.
    assert filled == sorted(filled)
    assert len(set(filled)) >= 4
    # One entry, updated in place, with the whole recording's buffer from the start.
    assert r['listedDuring'] == [1]
    assert [list(shape) for shape in r['shapesDuring']] == [[TIMEPOINTS, 1, 1024, 1024]]


def test_the_finished_live_result_is_the_recorded_stack(r):
    assert r['liveFilled'] == TIMEPOINTS, (r['recordingEnded'], r['samples'][-6:])
    assert r['liveShape'] == [TIMEPOINTS, 1, 1024, 1024]
    entry = r['liveEntry']
    assert entry['type'] == 'ViewOnlyResult' and entry['kind'] == 'image'
    # The live pass-through arranges frames as (timepoint, frame in stack, Y, X).
    assert entry['axes'] == ['T', 'Z', 'Y', 'X']
    # Timepoints differ (camera noise) and the cell is lit: a frame in the wrong place shows.
    assert r['distinctFrames'] and r['litCell'] > 3
    assert r['liveEqualsRaw']
    assert r['liveVsRaw'] == [1.0] * TIMEPOINTS
    # The viewer shows it.
    visible = [layer for layer in r['layers'] if layer['visible']]
    assert len(visible) == 1 and visible[0]['shape'] == [TIMEPOINTS, 1, 1024, 1024]


def test_the_offline_reconstruction_of_the_finished_file_agrees_with_the_live_one(r):
    # Offline: opening any timepoint of the lapse (Current data is the first, scan0) makes
    # the whole lapse one T stack, with the interval as T scale and the camera's pixel
    # size from the recording's metadata. The live result is in pixels: the pass-through
    # live session only knows axes T, stack, Y, X (no scales).
    assert r['current']['dataset'] == 'scan0/Camera'
    assert r['current']['axes'] == ['T', 'Y', 'X']
    assert r['offline']['type'] == 'TimeLapseResult'
    assert r['offline']['shape'] == [TIMEPOINTS, 1024, 1024]
    assert r['offline']['axes'] == ['T', 'Y', 'X']
    assert r['offline']['scales'] == pytest.approx([INTERVAL_S, 0.03, 0.03])
    assert r['offline']['unit'] == 'um'
    assert r['liveEntry']['scales'] == [1.0, 1.0, 1.0, 1.0] and r['liveEntry']['unit'] == 'px'
    # Same pixels: the live result is the offline one with the stack axis added.
    assert r['offlineEqualsRaw']
    assert r['liveEqualsRaw']
