"""Widefield demo: a short camera timelapse run from the Timelapse panel, opened
in ImProcess -- one run of the real program.

The interval the operator set (2 s, start to start) is the ground truth: the
recording is one file with one group per timepoint, and ImProcess has to open it
as one T stack whose T scale is that interval, at the camera's pixel size, with
the cell lit in every timepoint (the Timelapse panel switches the laser on only
around each timepoint, so a dark frame would show a timepoint that lost its light).

The Timelapse panel's settings have no script API yet (only start, stop and
status); the script sets them in the widget on the GUI thread.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

TIMEPOINTS = 4
INTERVAL_S = 2.0

SCRIPT = '''
import h5py
import numpy as np
from imswitch.testing.improcess import ImProcess
from imswitch.testing._test._acquire_then_process import correlation, newestRecording

CAMERA, TIMEPOINTS, INTERVAL = 'Camera', %(timepoints)d, %(interval)r

# -- acquire: the Timelapse panel ---------------------------------------------
panel = rig.controllers['imcontrol'].controllers['Timelapse']._widget
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 50)         # ms
api.imcontrol.setRecFileFormat('HDF5')
api.imcontrol.setRecFilename('lapse')


def configure():
    panel.setKind('camera')
    panel.setTimepoints(TIMEPOINTS)
    panel.setIntervalS(INTERVAL)
    panel.setIntervalMode('start_to_start')
    panel.setFramesPerPoint(1)
    panel.setLaserChecked('640', True)
    panel.setLaserPower('640', 5)
    panel.setSingleFile(True)
rig.onGui(configure)
laserBefore = api.imcontrol.getLaserActive('640')

api.imcontrol.startTimelapse()
started = api.imcontrol.getTimelapseStatus()
rig.waitUntil(lambda: not api.imcontrol.getTimelapseStatus()['running'], timeout=60,
              what='the timelapse to end')
final = api.imcontrol.getTimelapseStatus()
path = newestRecording(api, 'lapse', CAMERA)
with h5py.File(path, 'r') as file:
    groups = sorted(file.keys())
    perPoint = [file[g][CAMERA + '/data'][...] for g in groups]
    attrs = [{k: (v.decode() if isinstance(v, bytes) else v)
              for k, v in file[g][CAMERA + '/metadata/timelapse'].attrs.items()} for g in groups]
raw = np.concatenate(perPoint)

# -- process: the ImProcess window ---------------------------------------------
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
ip.selectReconstructor('view-only')
current = ip.open(path)
results = ip.results()
stack = ip.data()
layers = ip.viewerLayers()
rig.screenshot('timelapse')
rig.report(
    started=started, final=final, groups=groups, current=current, results=results,
    layers=layers, shape=list(stack.shape), sameAsFile=bool(np.array_equal(stack, raw)),
    indexes=[int(a['index']) for a in attrs], totals=[int(a['total']) for a in attrs],
    scheduled=[float(a['scheduled_offset_s']) for a in attrs],
    slips=[float(a['slip_s']) for a in attrs], lasers=[a['lasers'] for a in attrs],
    darkLevel=[float(np.percentile(f, 5)) for f in stack],
    bright=[float(np.percentile(f, 99.9)) for f in stack],
    firstVsLast=correlation(stack[0], stack[-1]),
    laserBefore=laserBefore, laserAfter=api.imcontrol.getLaserActive('640'),
)
''' % {'timepoints': TIMEPOINTS, 'interval': INTERVAL_S}


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('timelapse'), demo='widefield')


def test_the_timelapse_runs_every_timepoint_on_the_interval_it_was_given(r):
    assert r['started']['running'] and r['started']['kind'] == 'camera'
    assert r['started']['total'] == TIMEPOINTS
    assert r['final']['running'] is False
    assert r['final']['message'] == f'Done: {TIMEPOINTS}/{TIMEPOINTS} timepoints.'
    # One group per timepoint in the one file, each told where it sits.
    assert r['groups'] == [f'scan{i}' for i in range(TIMEPOINTS)]
    assert r['indexes'] == list(range(TIMEPOINTS))
    assert r['totals'] == [TIMEPOINTS] * TIMEPOINTS
    # Due at i * interval from the start; a fixed cadence, no slip on a 50 ms frame.
    assert r['scheduled'] == pytest.approx([i * INTERVAL_S for i in range(TIMEPOINTS)], abs=0.05)
    assert max(r['slips']) < 0.5
    assert all('640' in lasers for lasers in r['lasers'])
    # The panel lights the laser only around the timepoints and leaves it off.
    assert r['laserBefore'] is False and r['laserAfter'] is False


def test_improcess_opens_the_timelapse_as_one_t_stack_with_the_interval_as_its_scale(r):
    # Quick load opens the first timepoint's group; the time-lapse result joins them all.
    assert r['current']['dataset'] == 'scan0/Camera'
    assert len(r['results']) == 1
    stack = r['results'][0]
    assert stack['type'] == 'TimeLapseResult' and stack['kind'] == 'image'
    assert stack['shape'] == [TIMEPOINTS, 1024, 1024] == r['shape']
    assert stack['axes'] == ['T', 'Y', 'X']
    assert stack['scales'] == pytest.approx([INTERVAL_S, 0.03, 0.03])
    assert stack['dtype'] == 'uint16'
    assert r['sameAsFile']
    # The viewer shows that stack at that scale.
    assert [layer['shape'] for layer in r['layers'] if layer['type'] == 'Image'] == [[TIMEPOINTS, 1024, 1024]]
    assert r['layers'][0]['scale'] == pytest.approx([INTERVAL_S, 0.03, 0.03])


def test_the_cell_is_lit_and_there_in_every_timepoint(r):
    for dark, bright in zip(r['darkLevel'], r['bright']):
        assert bright > 3 * dark
    # The same cell at every timepoint (the stage did not move).
    assert r['firstVsLast'] > 0.9
