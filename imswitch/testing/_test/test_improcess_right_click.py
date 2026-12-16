"""Right-drag in the ImProcess viewer: the menu offers what fits, adding an ROI
lands in the right pixels, 'Process with' opens a panel and does not run it.

One run of the real program. The right-drag is fed to the viewer's own mouse
callback as press / moves / release events; the menu is built (and its
screenshot taken) instead of blocking in ``exec_``.
"""
import os

import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

SCRIPT = '''
import os
from types import SimpleNamespace
import numpy as np
import tifffile
from imswitch.testing.improcess import ImProcess

stack = np.random.default_rng(0).integers(0, 1000, (6, 96, 128)).astype(np.uint16)
source = os.path.join(rig.folder, 'stack.ome.tiff')
tifffile.imwrite(source, stack, metadata={'axes': 'TYX', 'PhysicalSizeX': 0.1, 'PhysicalSizeXUnit': 'um',
                                           'PhysicalSizeY': 0.1, 'PhysicalSizeYUnit': 'um'})
ip = ImProcess(rig)
ip.selectReconstructor('view-only')
ip.open(source)
main = ip._main
actions = main.viewerActions
viewer = ip._view.reconstructionWidget.napariViewer
captured = []
actions.handler._finish = captured.append          # the menu is built below, not exec_'d


def drag(start, end, shift=False):
    """A right-drag as napari delivers it to mouse_drag_callbacks."""
    ev = SimpleNamespace(type='mouse_press', button=2, position=start, pos=np.array(start),
                         modifiers=['Shift'] if shift else [])
    gen = actions.handler._onMouse(viewer, ev)
    next(gen)
    ev.type, ev.position, ev.pos = 'mouse_move', end, np.array(end)
    next(gen)
    ev.type = 'mouse_release'
    try:
        next(gen)
    except StopIteration:
        pass
    rig.settle(0.3)


def gui(fn):
    return rig.onGui(fn)


layer = gui(lambda: [l for l in viewer.layers if type(l).__name__ == 'Image'][-1])
scale = tuple(float(v) for v in gui(lambda: layer.scale)[-2:])
# world rectangle = data pixels rows 10..40, cols 20..60 (scale/translate of the layer)
tr = tuple(float(v) for v in gui(lambda: layer.translate)[-2:])
start = (tr[0] + 10 * scale[0], tr[1] + 20 * scale[1])
end = (tr[0] + 40 * scale[0], tr[1] + 60 * scale[1])
gui(lambda: drag(start, end))
rig.waitUntil(lambda: bool(captured), 10, 'the gesture reaching the handler')
context = captured[-1]
gesture = context.gesture
offered = gui(lambda: [(a.actionId, ok) for a, ok, _ in actions.registry.actionsFor(context)])
labels = []


def build():
    menu = actions.handler.buildMenu(context)
    menu.show()
    for entry in menu.actions():
        if entry.menu() is not None:
            labels.append((entry.text(), [e.text() for e in entry.menu().actions()]))
    process = [e for e in menu.actions() if e.menu() is not None][0]
    menu.setActiveAction(process)
    process.menu().popup(menu.pos() + menu.actionGeometry(process).topRight())
    from qtpy import QtWidgets
    QtWidgets.QApplication.processEvents()
    shot = os.path.join(rig.folder, 'improcess-menu.png')
    menu.grab().save(shot)
    sub = process.menu().grab()
    sub.save(os.path.join(rig.folder, 'improcess-submenu.png'))
    menu.close()
    return shot


shot = gui(build)

# Add ROI from rectangle
run = lambda actionId: gui(lambda: actions.registry.run(actions.registry._actions[actionId], context))
ok = run('improcess.roi-from-rectangle')
roi = gui(lambda: [(r.roi_type, tuple(r.bounds)) for r in ip._view.roiManagerWidget.rois()])

# Process with: opens the panel, does not run
before = len(ip.results())
pid = 'projection'
gui(lambda: actions.chooseProcessor(pid, context))
rig.settle(0.5)
loaded = gui(lambda: ip._view.runtimeAnalysisToolIdsLoaded())
after = len(ip.results())
recent = actions._recent.load()

# Line profile
gui(lambda: drag(start, end, shift=True))
rig.waitUntil(lambda: captured[-1].gesture == 'line', 10, 'a line gesture')
ok_line = gui(lambda: actions.registry.run(actions.registry._actions['improcess.line-profile'], captured[-1]))
rig.report(gesture=gesture, offered=offered, labels=labels, roi_ok=ok, roi=roi, scale=scale,
           process_loaded=loaded, results_before=before, results_after=after, recent=recent,
           profile_ok=ok_line, shot=shot, folder=rig.folder, line_gesture=captured[-1].gesture)
'''


def test_right_drag_menu_roi_and_process_with(tmp_path):
    rep = story(SCRIPT, tmp_path, modules=['improcess'])
    assert rep['gesture'] == 'rect'
    ids = [a for a, ok in rep['offered'] if ok]
    assert 'improcess.roi-from-rectangle' in ids and 'improcess.crop-rectangle' in ids
    assert ('Process with', ) == tuple(l[0] for l in rep['labels'])[:1]
    assert 'Projection' in rep['labels'][0][1] or any('roject' in x for x in rep['labels'][0][1])
    assert rep['roi_ok'] and len(rep['roi']) == 1
    bounds = sorted(rep['roi'][0][1])
    assert 10 in bounds and 40 in bounds and 20 in bounds and 60 in bounds
    assert 'projection' in rep['process_loaded'] and rep['recent'][0] == 'projection'
    assert rep['results_after'] == rep['results_before']      # opened, not run
    assert rep['profile_ok'] and rep['line_gesture'] == 'line'
