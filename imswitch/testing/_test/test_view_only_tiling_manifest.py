"""Opening a tiling run (``tiles.json``) while only View only is loaded must say so.

Quick load makes the manifest the current data, but View only takes images only.
That used to leave the window empty with one line in the log; the status bar now
tells the user what the source is and what to load.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

SCRIPT = '''
import os
from imswitch.improcess._test._tiling_timelapse_fixtures import smooth_scene, write_tiling
from imswitch.testing.improcess import ImProcess

manifest = write_tiling(os.path.join(rig.folder, 'tiles'), smooth_scene((200, 200)))
ip = ImProcess(rig)
ip.selectReconstructor('view-only')
current = ip.open(str(manifest))
statusBar = ip._view.statusBar()
shown = rig.onGui(lambda: statusBar.currentMessage())
rig.report(current=current, results=ip.results(), status=shown)
'''


def test_a_tiling_run_opened_with_view_only_says_what_to_load(tmp_path):
    r = story(SCRIPT, tmp_path, modules=['improcess'])
    assert r['current']['dataset'] == 'tiling-manifest'
    assert r['results'] == []
    assert 'tiling run' in r['status'] and 'Tiling mosaic' in r['status']
