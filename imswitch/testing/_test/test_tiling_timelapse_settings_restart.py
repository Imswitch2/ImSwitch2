"""The Tiling and Timelapse panels start the next session as they were left.

Their settings (grid, step, options, timepoints, interval) were lost at every
restart: only some panels were registered with the widget-state persistence.
Two runs of the real program on one HOME; the runner's own shutdown does not
save widget states, so the first run saves them as the application does on a
user's close.
"""
import pytest

from ._acquire_then_process import story

pytestmark = pytest.mark.nohardware

FIRST = '''
from imswitch.imcommon.model import getWidgetStatePersistence
c = rig.controllers['imcontrol'].controllers
t, l = c['Tiling']._widget, c['Timelapse']._widget
rig.onGui(lambda: (t.setDefaultTileCounts(5, 2), t.setDefaultStep(42.0), t.setDefaultSettleTimeMs(300.0),
                   t.saveTilesCheck.setChecked(True), t.setDefaultTileOrientation(True, False, True),
                   l.setTimepoints(7), l.setIntervalS(12.5), l.setFramesPerPoint(3)))
rig.report(saved=getWidgetStatePersistence().saveAllWidgetStates('default'))
'''

SECOND = '''
c = rig.controllers['imcontrol'].controllers
t, l = c['Tiling']._widget, c['Timelapse']._widget
rig.settle(1)
rig.report(tiles=[t.getNTilesX(), t.getNTilesY()], step=t.getTileStepUm(), settle=t.getSettleTimeMs(),
           saveTiles=t.getSaveTiles(), orientation=list(t.getTileOrientation()),
           timepoints=l.getTimepoints(), interval=l.getIntervalS(), frames=l.getFramesPerPoint())
'''


def test_tiling_and_timelapse_settings_survive_a_restart(tmp_path):
    story(FIRST, tmp_path, setup='widefield_mock_setup.json', modules=['imcontrol'])
    r = story(SECOND, tmp_path, setup='widefield_mock_setup.json', modules=['imcontrol'])
    assert r['tiles'] == [5, 2]
    assert (r['step'], r['settle'], r['saveTiles']) == (42.0, 300.0, True)
    assert r['orientation'] == [True, False, True]
    assert (r['timepoints'], r['interval'], r['frames']) == (7, 12.5, 3)


FIRST_VIEW = '''
from imswitch.imcommon.model import getWidgetStatePersistence
names = api.imcontrol.getSelectedDetectors()
api.imcontrol.setDetectorSelected(names[-1], False)
c = rig.controllers['imcontrol'].controllers
rig.settle(0.5)
rig.report(before=names, left=api.imcontrol.getSelectedDetectors(),
           saved=getWidgetStatePersistence().saveAllWidgetStates('default'))
'''

SECOND_VIEW = '''
rig.settle(1)
rig.report(now=api.imcontrol.getSelectedDetectors())
'''


def test_a_detector_left_out_under_acquire_with_stays_out_after_a_restart(tmp_path):
    first = story(FIRST_VIEW, tmp_path, setup='simple_mock_setup.json', modules=['imcontrol'])
    assert len(first['before']) > 1 and len(first['left']) == len(first['before']) - 1
    second = story(SECOND_VIEW, tmp_path, setup='simple_mock_setup.json', modules=['imcontrol'])
    assert second['now'] == first['left']
