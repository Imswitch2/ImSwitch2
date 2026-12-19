"""Right-click actions that need more than the widefield demo, and a real mouse:
the scan region (STED demo, simple point scan), the smart-pipeline ROI (EtSTED
advanced demo) and an actual right-drag on the canvas with a click on the open
menu (Qt test events on the real napari canvas under Xvfb)."""
import pytest

from imswitch.testing import realViewerAvailable, run

pytestmark = [pytest.mark.nohardware,
              pytest.mark.skipif(not realViewerAvailable(), reason='needs the real viewer')]

SCAN = '''
from imswitch.imcommon.model.viewer_actions import GestureContext, RECT
image = rig.views['imcontrol'].widgets['Image']
viewer = image.napariViewer
scanPanel = rig.controllers['imcontrol'].controllers['Scan']
handle = api.imcontrol.runScan()
while not handle.done:
    sleep(0.2)
rig.waitUntil(lambda: rig.onGui(lambda: scanPanel._shownReference() is not None), 60, 'overview geometry')
ref = rig.onGui(lambda: scanPanel._simple()['reference'])
def layer():
    return image.imgLayers[next(n for n in image.imgLayers if ref in n)] if any(ref in n for n in image.imgLayers) else image.imgLayers[next(iter(image.imgLayers))]
def go():
    lay = layer(); h, w = lay.data.shape[-2:]
    s = tuple(lay.scale)[-2:]
    ctx = GestureContext(gesture=RECT, points=[(h*.25*s[0], w*.25*s[1]), (h*.75*s[0], w*.75*s[1])], layer=lay, viewer=viewer)
    reg = image.viewerActions
    offered = {a.actionId: (ok, why) for a, ok, why in reg.actionsFor(ctx)}
    before = scanPanel._simple()['acquisition']
    done = reg.run(reg._actions['scan.regionFromRect'], ctx)
    after = scanPanel._simple()['acquisition']
    return offered['scan.regionFromRect'], done, repr(before.regions), repr(after.regions)
rig.report(res=rig.onGui(go), ref=ref)
'''

SMART = '''
from imswitch.imcommon.model.viewer_actions import GestureContext, RECT
image = rig.views['imcontrol'].widgets['Image']
viewer = image.napariViewer
ctl = rig.controllers['imcontrol'].controllers['SmartPipeline']
from imswitch.imcommon.model.smartpipeline import Live, Sink, SmartPipelineDocument
from imswitch.imcommon.model.workflow.steps import Process, Workflow
import tempfile, os
wf = Workflow('rois', [Live('cam', detector='Camera'),
    Process('dff', 'roi-dff', {'frame': 'detector:Camera', 'mask_source': 'segment', 'baseline_frames': 2, 'threshold': 0.3, 'min_area': 5, 'smooth_sigma': 0.0, 'generation': 4}, inputs=['cam']),
    Sink('log', 'event-log', inputs=['dff'])])
path = SmartPipelineDocument(wf).save(os.path.join(tempfile.mkdtemp(), 'rois.json'))
rig.onGui(lambda: ctl.setPipelinePath(str(path)))
cam = rig.onGui(lambda: ctl._camera())
api.imcontrol.setLiveViewActive(True)
rig.waitUntil(lambda: rig.onGui(lambda: any(cam in n for n in image.imgLayers)), 30, 'live frame')
def go():
    name = next(n for n in image.imgLayers if cam in n)
    lay = image.imgLayers[name]; h, w = lay.data.shape[-2:]; s = tuple(lay.scale)[-2:]
    ctx = GestureContext(gesture=RECT, points=[(h*.25*s[0], w*.25*s[1]), (h*.5*s[0], w*.5*s[1])], layer=lay, viewer=viewer, extra={})
    reg = image.viewerActions
    off = {a.actionId: (ok, why) for a, ok, why in reg.actionsFor(ctx)}
    n0 = len(ctl._rois) if ctl._rois is not None else 0
    done = reg.run(reg._actions['regions.smartRoi'], ctx)
    return off.get('regions.smartRoi'), done, n0, len(ctl._rois) if ctl._rois is not None else 0
rig.report(res=rig.onGui(go), cam=cam)
'''

CLICK = '''
from qtpy import QtCore, QtWidgets, QtGui
from qtpy.QtTest import QTest
image = rig.views['imcontrol'].widgets['Image']
viewer = image.napariViewer
api.imcontrol.setDetectorToRecord(-1)
api.imcontrol.setLiveViewActive(True)
def layer():
    return image.imgLayers[next(iter(image.imgLayers))]
rig.waitUntil(lambda: rig.onGui(lambda: bool(image.imgLayers) and layer().data.size > 4), 30, 'frame')
h, w = rig.onGui(lambda: tuple(int(v) for v in layer().data.shape[-2:]))
log = {}
def drag():
    canvas = viewer.window._qt_viewer.canvas.native
    canvas.window().show(); QtWidgets.QApplication.processEvents()
    size = canvas.size()
    # find pixel mapping empirically: napari gives canvas->world via viewer.cursor after a mouse move
    pts = {}
    for key, (x, y) in {'a': (size.width() * .3, size.height() * .3), 'b': (size.width() * .6, size.height() * .6)}.items():
        QTest.mouseMove(canvas, QtCore.QPoint(int(x), int(y))); QtWidgets.QApplication.processEvents()
        pts[key] = (int(x), int(y), tuple(viewer.cursor.position))
    log['pts'] = pts
    def pick():
        pop = QtWidgets.QApplication.activePopupWidget()
        log.setdefault('polls', 0); log['polls'] += 1
        if pop is None:
            if log['polls'] < 100:
                QtCore.QTimer.singleShot(50, pick)
            return
        entries = [(a.text(), a.isEnabled()) for a in pop.actions() if a.text()]
        log['entries'] = entries
        target = next(a for a in pop.actions() if a.text() == 'Set camera ROI to this rectangle')
        rect = pop.actionGeometry(target)
        log['clicked'] = target.text()
        QTest.mouseClick(pop, QtCore.Qt.LeftButton, pos=rect.center())
    QtCore.QTimer.singleShot(200, pick)
    a, b = pts['a'], pts['b']
    log['zoomBefore'] = float(viewer.camera.zoom)
    QTest.mousePress(canvas, QtCore.Qt.RightButton, pos=QtCore.QPoint(a[0], a[1]))
    for i in range(1, 11):
        QTest.mouseMove(canvas, QtCore.QPoint(a[0] + (b[0] - a[0]) * i // 10, a[1] + (b[1] - a[1]) * i // 10))
        QtWidgets.QApplication.processEvents()
    log['zoomDuring'] = float(viewer.camera.zoom)     # napari zoomed on a right-drag before
    QTest.mouseRelease(canvas, QtCore.Qt.RightButton, pos=QtCore.QPoint(b[0], b[1]))
    for _ in range(100):
        QtWidgets.QApplication.processEvents(); QTest.qWait(30)
        if 'clicked' in log: break
    QTest.qWait(300)
rig.onGui(drag)
rig.waitUntil(lambda: rig.onGui(lambda: tuple(int(v) for v in layer().data.shape[-2:])) != (h, w), 20, 'cropped frame')
rig.report(log={k: v for k, v in log.items()}, before=[h, w], after=rig.onGui(lambda: [int(v) for v in layer().data.shape[-2:]]))
'''


def test_scan_region_from_a_rectangle_sets_the_acquisition_region(tmp_path):
    got = run(SCAN, setup='sted_mock_setup', modules=['imcontrol'], viewer='real',
              home=tmp_path, timeout=120).check().reported
    offered, done = got['res'][0], got['res'][1]
    assert offered[0] and done
    assert got['res'][2] != got['res'][3]


def test_smart_pipeline_roi_from_a_rectangle_adds_a_roi(tmp_path):
    got = run(SMART, setup='etsted_advanced_mock_setup', modules=['imcontrol'], viewer='real',
              home=tmp_path, timeout=120).check().reported
    offered, done, before, after = got['res']
    assert offered[0] and done and after == before + 1


def test_a_real_right_drag_and_a_click_on_the_open_menu_crop_the_camera(tmp_path):
    got = run(CLICK, demo='widefield', modules=['imcontrol'], viewer='real',
              home=tmp_path, timeout=120).check().reported
    assert got['log']['clicked'] == 'Set camera ROI to this rectangle'
    assert got['log']['zoomDuring'] == got['log']['zoomBefore']   # the right-drag did not zoom the view
    assert got['after'] != got['before'] and max(got['after']) < 1024
