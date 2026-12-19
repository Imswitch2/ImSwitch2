"""Hand-over without a file: ImControl records a stack *kept in memory* and
ImProcess receives it over the module channel, as the Multidata dock's
"In-memory recordings" setting says (list only, or open as current) -- one run
of the real program on the widefield demo.

Nothing is written to the recordings folder: what ImProcess shows has to be
the pixels the camera delivered, with the axes and the pixel size the
acquisition knew.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

FRAMES = 8
SCRIPT = '''
import glob
import os
import numpy as np
from imswitch.imcontrol.model import SaveMode
from imswitch.testing.improcess import ImProcess

CAMERA, FRAMES = 'Camera', %(frames)d
signals = api.imcontrol.signals()
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
mainWindow.setCurrentModule('imcontrol')
recordings = rig.controllers['imcontrol'].controllers['Recording']
# The Recording widget's "Save in memory for reconstruction" has no script API yet.
rig.onGui(lambda: recordings._widget.setRecSaveMode(SaveMode.RAM.value))
api.imcontrol.setLaserActive('640', True)
api.imcontrol.setLaserValue('640', 5)
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 50)
api.imcontrol.setDetectorToRecord(CAMERA)
api.imcontrol.setRecModeSpecFrames(FRAMES)


def record(name):
    api.imcontrol.setRecFilename(name)
    callAndWaitForSignal(signals.recordingEnded, api.imcontrol.startRecording, timeout=60)
    rig.settle(1.0)


# First as "List only", the default: a row to open by hand, nothing opened.
record('listed')
afterList = dict(memory=ip.memoryRecordings(), multi=ip.multiData(), loaded=ip.loaded(),
                 current=ip.currentData(), results=len(ip.results()))
# Then "Open as current data": it opens by itself.
ip.setMemoryRecordingPolicy('current')
record('opened')
current = ip.currentData()
results = ip.results()
data = ip.data()
layers = ip.viewerLayers()
mainWindow.setCurrentModule('improcess')
rig.screenshot('memory_handover')
api.imcontrol.setLaserActive('640', False)
rig.report(
    afterList=afterList, memory=ip.memoryRecordings(), current=current, results=results,
    layers=layers, files=sorted(glob.glob(os.path.join(os.path.dirname(api.imcontrol.getRecFolder()), '**', '*'), recursive=True)),
    dtype=str(data.dtype), shape=list(data.shape),
    darkLevel=float(np.percentile(data[0], 5)), bright=float(np.percentile(data[0], 99.9)),
    frameToFrame=float(np.abs(np.diff(data.astype(float), axis=0)).mean()),
)
''' % {'frames': FRAMES}


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('memory'), demo='widefield')


def test_a_recording_kept_in_memory_is_listed_and_not_opened_by_default(r):
    after = r['afterList']
    assert after['memory'] == ['listed_rec_Camera.hdf5']
    assert after['multi'] == ['listed_rec_Camera.hdf5']
    assert after['loaded'] == [] and after['current'] is None and after['results'] == 0


def test_a_recording_kept_in_memory_opens_as_current_data_without_a_file(r):
    assert r['memory'] == ['listed_rec_Camera.hdf5', 'opened_rec_Camera.hdf5']
    # No file for either: ImControl wrote nothing under the recordings folder.
    assert not [name for name in r['files'] if 'rec_Camera' in name]

    current = r['current']
    assert current['name'] == 'opened_rec_Camera.hdf5'
    assert current['path'] is None
    assert current['dataset'] == 'Camera'
    assert current['shape'] == [FRAMES, 1024, 1024]
    assert current['axes'] == ['T', 'Y', 'X']
    assert current['scales'][1:] == pytest.approx([0.03, 0.03])
    assert current['unit'] == 'um'

    # View only published it, untouched, and the viewer shows it at that scale.
    assert len(r['results']) == 1
    assert r['results'][0]['type'] == 'ViewOnlyResult'
    assert r['results'][0]['shape'] == [FRAMES, 1024, 1024]
    assert [layer['shape'] for layer in r['layers'] if layer['type'] == 'Image'] == [[FRAMES, 1024, 1024]]
    assert r['layers'][0]['scale'][1:] == pytest.approx([0.03, 0.03])


def test_the_pixels_that_arrive_in_memory_are_the_cell(r):
    assert r['shape'] == [FRAMES, 1024, 1024] and r['dtype'] == 'uint16'
    assert r['bright'] > 3 * r['darkLevel']
    # Frames differ (camera noise), they are not one frame repeated.
    assert r['frameToFrame'] > 0
