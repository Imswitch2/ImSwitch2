"""ImControl's Live Reconstruction panel, free-running, on the mock MoNaLISA
live setup (the one shipped setup that lists the panel) -- one run of the real
program, ImControl only.

Neither the widefield nor the monalisa *demo* lists the LiveRecon panel in its
``availableWidgets``, so the story names the setup ``mock_scan_monalisa_live``.

Ground truth: the panel keeps the raw frames it fed to the reconstructor
(``Keep raw frames``); the pass-through View only reconstructor must hand back
exactly those frames, as a stack of the size asked for, one stack per
``Frames per update``. The detector must be leased while the run is live and
free after Stop, and nothing may be logged as an error.
"""
import pytest

from imswitch.testing import run

pytestmark = pytest.mark.nohardware

FRAMES = 6

SCRIPT = '''
import numpy as np
from imswitch.testing._test._acquire_then_process import correlation
from imswitch.imcontrol.view.widgets.LiveReconWidget import MODE_FREE, DISPLAY_PANEL

CAMERA, FRAMES = 'Camera', %(frames)d
main = rig.controllers['imcontrol']
panel = main.controllers['LiveRecon']
widget = panel._widget
detectors = main._ImConMainController__masterController.detectorsManager
leases = detectors._leaseTable

def configure():
    widget.setMode(MODE_FREE)
    widget.setDisplayTarget(DISPLAY_PANEL)
    widget.setFramesPerUpdate(FRAMES)
    widget.setKeepRaw(True)
    widget.setSelectedReconstructor('view-only')
rig.onGui(configure)
offered = rig.onGui(lambda: panel.reconstructorIds)
active = rig.onGui(lambda: panel.activeReconstructorId)
leasedBefore = rig.onGui(lambda: leases.isLeased(CAMERA))

rig.onGui(lambda: panel.setLiveEnabled(True))
armed = rig.onGui(lambda: (panel.isLive, panel.hasActiveRun))
leasedDuring = rig.onGui(lambda: leases.isLeased(CAMERA))
rig.waitUntil(lambda: widget.getImage() is not None, timeout=60, what='a live result')
statusLive = rig.onGui(widget.statusText)
shown = np.array(rig.onGui(widget.getImage))
held = rig.onGui(lambda: panel._heldResult)
rig.screenshot('live_recon_panel')

rig.onGui(lambda: panel.setLiveEnabled(False))
rig.waitUntil(lambda: not panel.hasActiveRun, timeout=30, what='the run to finish')
leasedAfter = rig.onGui(lambda: leases.isLeased(CAMERA))
statusAfter = rig.onGui(widget.statusText)
raw = rig.onGui(lambda: panel.rawStack)
result = rig.onGui(lambda: panel._heldResult)
data = np.asarray(result.data)
rawData = np.asarray(raw.data)

rig.report(
    offered=offered, active=active, leasedBefore=leasedBefore, armed=armed,
    leasedDuring=leasedDuring, leasedAfter=leasedAfter, statusLive=statusLive,
    statusAfter=statusAfter, shownShape=list(shown.shape), resultShape=list(data.shape),
    axes=[str(a) for a in result.axis_labels], rawShape=list(rawData.shape),
    rawComplete=bool(raw.complete), rawDtype=str(rawData.dtype),
    liveIsOn=bool(rig.onGui(lambda: panel.isLive)),
    resultEqualsRaw=bool(np.array_equal(data[0], rawData)),
    # The panel shows the middle plane of the stack (the pass-through's Z axis).
    shownIsMiddlePlane=bool(np.array_equal(shown, data[0, FRAMES // 2])),
    shownVsRaw=correlation(shown, rawData[FRAMES // 2]),
    litFrames=[float(np.percentile(f, 99.9) / max(np.percentile(f, 5), 1.0)) for f in rawData],
    shapeMatchesCamera=list(rawData.shape[1:]) == list(reversed(
        detectors[CAMERA].shape)),
)
''' % {'frames': FRAMES}


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    result = run(SCRIPT, setup='mock_scan_monalisa_live', modules=('imcontrol',),
                 home=tmp_path_factory.mktemp('liverecon'), timeout=180.0, viewer='stub')
    result.check()      # no error log line, no dialog, no shutdown error
    return dict(result.reported)


def test_the_panel_offers_the_setups_reconstructors_and_runs_free(r):
    assert r['offered'] == ['monalisa', 'view-only']
    assert r['active'] == 'view-only'
    assert r['armed'] == [True, True]
    assert r['statusLive'].startswith(('Armed', 'Live'))


def test_the_result_is_the_frames_the_panel_kept(r):
    # One stack of the size asked for, arranged (T, stack, Y, X) with the camera's pixels.
    assert r['resultShape'] == [1, FRAMES, 800, 800]
    assert r['axes'] == ['T', 'Z', 'Y', 'X']
    assert r['rawShape'] == [FRAMES, 800, 800] and r['rawComplete']
    assert r['shapeMatchesCamera']
    # The pass-through hands back exactly what the detector delivered.
    assert r['resultEqualsRaw']
    assert all(lit > 1.5 for lit in r['litFrames'])
    # What the panel shows is the middle plane of that stack.
    assert r['shownShape'] == [800, 800]
    assert r['shownIsMiddlePlane'] and r['shownVsRaw'] == 1.0


def test_stop_releases_the_camera(r):
    assert r['leasedBefore'] is False
    assert r['leasedDuring'] is True
    assert r['leasedAfter'] is False
    assert r['liveIsOn'] is False
    assert r['statusAfter'].startswith('Finished:') and 'raw frames kept: 6' in r['statusAfter']
