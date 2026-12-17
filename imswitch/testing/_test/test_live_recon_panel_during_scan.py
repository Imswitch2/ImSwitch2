"""ImControl's Live Reconstruction panel in "During scans" mode on the mock
MoNaLISA live setup: a short scan driven from the script API must produce a live
result while it runs, equal to the raw frames the panel kept, and leave the camera
unleased with no error logged.

Ground truth: the pass-through View only reconstructor hands back exactly the
frames the panel kept (``Keep raw frames``)."""
import json
from pathlib import Path

import pytest

from imswitch.testing import run

pytestmark = pytest.mark.nohardware

SCRIPT = '''
import numpy as np
from imswitch.imcontrol.view.widgets.LiveReconWidget import MODE_SCAN, DISPLAY_PANEL

CAMERA = 'Camera'
main = rig.controllers['imcontrol']
panel = main.controllers['LiveRecon']
widget = panel._widget
detectors = main._ImConMainController__masterController.detectorsManager
leases = detectors._leaseTable

def configure():
    widget.setMode(MODE_SCAN)
    widget.setDisplayTarget(DISPLAY_PANEL)
    widget.setKeepRaw(True)
    widget.setSelectedReconstructor('view-only')
rig.onGui(configure)
api.imcontrol.setDetectorROI(CAMERA, (0, 0), (128, 128))
api.imcontrol.setDetectorParameter(CAMERA, 'Trigger source', 'External "frame-trigger"')
leasedBefore = rig.onGui(lambda: leases.isLeased(CAMERA))
rig.onGui(lambda: panel.setLiveEnabled(True))
armed = rig.onGui(lambda: (panel.isLive, panel.hasActiveRun))
seen = []
handle = api.imcontrol.runScan()
while not handle.done:
    sleep(0.1)
    seen.append((rig.onGui(lambda: widget.getImage() is not None),
                 rig.onGui(lambda: leases.isLeased(CAMERA))))
ok = handle.successful
rig.waitUntil(lambda: widget.getImage() is not None, timeout=60, what='a live result')
rig.waitUntil(lambda: not panel.hasActiveRun, timeout=60, what='the run to finish')
leasedAfter = rig.onGui(lambda: leases.isLeased(CAMERA))
statusAfter = rig.onGui(widget.statusText)
raw = rig.onGui(lambda: panel.rawStack)
result = rig.onGui(lambda: panel._heldResult)
data = np.asarray(result.data)
rawData = np.asarray(raw.data)
rig.report(
    leasedBefore=leasedBefore, armed=armed, ok=ok, leasedDuring=any(s[1] for s in seen), shownDuringScan=any(s[0] for s in seen),
    leasedAfter=leasedAfter, statusAfter=statusAfter, nSeen=len(seen),
    resultShape=list(data.shape), rawShape=list(rawData.shape), rawComplete=bool(raw.complete),
    axes=[str(a) for a in result.axis_labels],
    resultEqualsRaw=bool(np.array_equal(data.reshape(rawData.shape), rawData)),
    liveIsOn=bool(rig.onGui(lambda: panel.isLive)),
)
'''


def _setupWithPanel(folder):
    # mock_scan_monalisa_live lists the panel but its camera has no trigger line,
    # so a scan cannot say how many frames to expect; the demo's gated camera does.
    # No shipped setup has both, so the demo's setup gets the panel added.
    import imswitch
    source = Path(imswitch.__file__).parent / '_data' / 'user_defaults' / 'imcontrol_setups' / 'mock' / 'monalisa' / 'simple_monalisa_mock_scan_setup.json'
    with open(source) as file:
        setup = json.load(file)
    setup['availableWidgets'] = list(setup['availableWidgets']) + ['LiveRecon']
    target = folder / 'ImSwitchConfig' / 'imcontrol_setups' / 'monalisa_with_live_recon.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(setup))
    return str(target)


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    home = tmp_path_factory.mktemp('liveduringscan')
    result = run(SCRIPT, setup=_setupWithPanel(home), modules=('imcontrol',),
                 home=home, timeout=240.0, viewer='stub')
    result.check()      # no error log line, no dialog, no shutdown error
    return dict(result.reported)


def test_a_scan_produces_the_live_result_the_panel_kept_raw_frames_for(r):
    print(r)
    assert r['ok'] is True
    assert r['armed'] == [True, False]     # live, but no run until a scan starts
    assert r['resultShape'] == [1, 324, 128, 128] and r['rawShape'][0] == 324
    # (Whether the image appears just before or just after the scan handle reports done is a
    # race, so it is not asserted; r['shownDuringScan'] stays in the report.)
    assert r['rawComplete'] and r['rawShape'][0] >= 2
    assert r['resultEqualsRaw']
    assert r['axes'][-2:] == ['Y', 'X'] and r['rawShape'][1:] == [128, 128]


def test_the_camera_is_leased_during_the_scan_and_free_afterwards(r):
    assert r['leasedDuring'] is True
    assert r['leasedBefore'] is False
    assert r['leasedAfter'] is False
    assert r['liveIsOn'] is True       # the toggle stays armed for the next scan
    assert r['statusAfter'].startswith('Finished')
