"""The viewer tools of ImControl on the real napari viewer (the grid test of
``imcontrol/_test/ui/test_liveview.py`` clicked a button that moved to the
ViewerTools panel; this one clicks it where it is)."""
import pytest

from imswitch.testing import realViewerAvailable, run

pytestmark = [pytest.mark.nohardware,
              pytest.mark.skipif(not realViewerAvailable(), reason='needs the real viewer')]

SCRIPT = '''
from qtpy import QtCore, QtTest
tools = rig.views['imcontrol'].widgets['ViewerTools']
viewer = rig.views['imcontrol'].widgets['Image'].napariViewer


def drawn():
    return [len(layer.data) for layer in viewer.layers if type(layer).__name__ == 'Shapes']


def click(button):
    QtTest.QTest.mouseClick(button, QtCore.Qt.LeftButton)


api.imcontrol.setDetectorToRecord(-1)
before = rig.onGui(drawn)
rig.onGui(click, tools.gridButton)
rig.waitUntil(lambda: tools.gridButton.isChecked(), 10, 'the grid button checked')
rig.waitUntil(lambda: any(drawn()), 10, 'a grid in a Shapes layer')
on = rig.onGui(drawn)
# The tools are one exclusive group: picking another tool takes the grid away.
rig.onGui(click, tools.panButton)
rig.waitUntil(lambda: not tools.gridButton.isChecked(), 10, 'the grid button unchecked')
rig.waitUntil(lambda: not any(drawn()), 10, 'the grid removed')
rig.report(before=before, on=on, after=rig.onGui(drawn))
'''


def test_the_grid_tool_draws_a_grid_and_removes_it(tmp_path):
    result = run(SCRIPT, demo='widefield', modules=['imcontrol'], viewer='real',
                 home=tmp_path, timeout=90).check()
    assert not any(result.reported['before'])
    assert max(result.reported['on']) > 4        # lines, not a single shape
    assert not any(result.reported['after'])
