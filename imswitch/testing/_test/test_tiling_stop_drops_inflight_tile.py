"""Stopping a tiling run while a tile is being grabbed drops that tile.

A grab cut short by Stop only has the buffered frame, possibly of the previous
stage position. It used to be kept as a tile and reported as "fell back to the
latest buffered frame", although the user had stopped the run.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

SCRIPT = '''
import os
api.imcontrol.setLaserValue('640', 3)
api.imcontrol.setLaserActive('640', True)
api.imcontrol.startTiling()
rig.waitUntil(lambda: api.imcontrol.isTilingRunning(), timeout=30, what='tiling to start')
rig.settle(0.3)
api.imcontrol.stopTiling()
rig.waitUntil(lambda: not api.imcontrol.isTilingRunning(), timeout=60, what='tiling to stop')
rig.settle(0.5)
logPath = os.path.join(os.path.expanduser('~'), 'ImSwitchConfig', 'logs', 'imswitch.log')
with open(logPath, encoding='utf-8') as f:
    log = f.read()
rig.report(stale='fell back to the latest buffered frame' in log)
'''


def test_stop_during_a_tile_grab_is_not_reported_as_a_stale_frame(tmp_path):
    r = story(SCRIPT, tmp_path)
    assert r['stale'] is False
