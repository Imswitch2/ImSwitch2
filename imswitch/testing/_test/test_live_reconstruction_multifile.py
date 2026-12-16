"""Widefield demo: ImProcess follows a camera timelapse written as one file per
timepoint (Timelapse panel, "single file" off) while it is still recording.
The live result must reach all timepoints, as it does for the one-file case
(``test_live_reconstruction.py``)."""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

TIMEPOINTS = 5
INTERVAL_S = 1.5

SCRIPT = '''
import os
import time

from imswitch.testing.improcess import ImProcess

CAMERA, TIMEPOINTS, INTERVAL = 'Camera', %(timepoints)d, %(interval)r


def filledTimepoints(data):
    data = data.reshape(data.shape[0], -1)
    return int((data.max(axis=1) > 0).sum())

mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
ip.selectReconstructor('view-only')
folder = api.imcontrol.getRecFolder()
os.makedirs(folder, exist_ok=True)
ip.watch(folder)

mainWindow.setCurrentModule('imcontrol')
panel = rig.controllers['imcontrol'].controllers['Timelapse']._widget
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 50)
api.imcontrol.setRecFileFormat('Zarr')
api.imcontrol.setRecFilename('lapse')


def configure():
    panel.setKind('camera')
    panel.setTimepoints(TIMEPOINTS)
    panel.setIntervalS(INTERVAL)
    panel.setIntervalMode('start_to_start')
    panel.setFramesPerPoint(1)
    panel.setLaserChecked('640', True)
    panel.setLaserPower('640', 5)
    panel.setSingleFile(False)
rig.onGui(configure)
api.imcontrol.startTimelapse()
started = time.monotonic()
samples = []
while time.monotonic() - started < 60:
    sleep(0.5)
    running = bool(api.imcontrol.getTimelapseStatus()['running'])
    listed = ip.results()
    filled = None
    if listed:
        filled = filledTimepoints(ip.data(listed[0]['name']))
    samples.append((round(time.monotonic() - started, 1), running, len(listed), filled))
    if not running and time.monotonic() - started > TIMEPOINTS * INTERVAL + 8:
        break
files = sorted(os.listdir(folder))
rig.report(files=files, samples=samples, finalFilled=samples[-1][3],
           listed=[e['name'] for e in ip.results()],
           perEntry={e['name']: filledTimepoints(ip.data(e['name'])) for e in ip.results()})
''' % {'timepoints': TIMEPOINTS, 'interval': INTERVAL_S}


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    return story(SCRIPT, tmp_path_factory.mktemp('live_multi'), demo='widefield')


def test_the_live_result_reaches_every_timepoint_of_a_one_file_per_timepoint_lapse(r):
    print(r['samples'], r['perEntry'])
    assert len(r['files']) == TIMEPOINTS
    assert r['finalFilled'] == TIMEPOINTS
    # One entry for the whole lapse, grown in place while it was recorded; the
    # later timepoint files are not queued as jobs of their own.
    assert r['listed'] == ['lapse_rec_time0_Camera.zarr']
    assert r['perEntry'] == {'lapse_rec_time0_Camera.zarr': TIMEPOINTS}
    growth = [s[3] for s in r['samples'] if s[1] and s[3]]
    assert growth == sorted(growth) and len(set(growth)) >= 3 and max(growth) < TIMEPOINTS
