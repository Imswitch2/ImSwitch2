"""A user menu entry (a Python file in the viewer_actions folder) appears in the
live view's menu and runs with the same ``api`` as an ImScripting script."""
import os

import pytest

from imswitch.testing import realViewerAvailable, run

pytestmark = [pytest.mark.nohardware,
              pytest.mark.skipif(not realViewerAvailable(), reason='needs the real viewer')]

SCRIPT = '''
import os
from imswitch.imcommon.model import dirtools
from imswitch.imcommon.model.viewer_actions import GestureContext, POINT
image = rig.views['imcontrol'].widgets['Image']
folder = os.path.join(dirtools.UserFileDirs.Root, 'viewer_actions')
os.makedirs(folder, exist_ok=True)
marker = os.path.join(folder, 'marker.txt')
with open(os.path.join(folder, 'where_is_the_stage.py'), 'w') as f:
    f.write(f"""
LABEL = 'Write stage position'
GESTURES = ['point']
def run(context, api):
    with open({marker!r}, 'w') as out:
        out.write(repr(sorted(api.imcontrol.getPositionerPositions())) + repr(context.center))
""")
def go():
    registry = image.viewerActions
    context = GestureContext(gesture=POINT, points=[(5.0, 6.0)], viewer=image.napariViewer)
    registry.refresh()
    offered = [a.actionId for a, ok, why in registry.actionsFor(context)]
    done = registry.run(registry._actions['user.where_is_the_stage'], context)
    return offered, done
offered, done = rig.onGui(go)
rig.report(offered=offered, done=done, written=open(marker).read() if os.path.exists(marker) else None)
'''


def test_a_user_action_file_adds_a_menu_entry_that_uses_the_api(tmp_path):
    got = run(SCRIPT, demo='widefield', modules=['imcontrol'], viewer='real',
              home=tmp_path, timeout=120).check().reported
    assert 'user.where_is_the_stage' in got['offered'] and got['done']
    assert 'Stage XY' in got['written'] and '(5.0, 6.0)' in got['written']
