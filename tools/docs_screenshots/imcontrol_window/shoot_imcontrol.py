"""Full-window ImControl screenshot on the two-colour virtual cell.

Run (from the dev checkout, private home; see env.sh):
  xvfb-run -a -s "-screen 0 1920x1080x24" python shoot_imcontrol.py OUT.png [options]
Starts the real ImSwitch main() with --setup confocal_two_colour, sets the lasers in
the Laser panel, puts a two-channel acquisition on the Scan panel, presses Start,
waits for the scan to end, auto-levels, sets green/magenta additive and grabs the window.
"""
import argparse, os, sys, time, dataclasses, json
ap = argparse.ArgumentParser()
ap.add_argument('out')
ap.add_argument('--setup', default='confocal_two_colour')
ap.add_argument('--step', type=float, default=0.08)
ap.add_argument('--dwell', type=float, default=10e-6)
ap.add_argument('--size', type=float, nargs=2, default=(44.0, 35.0))
ap.add_argument('--centre', type=float, nargs=2, default=(0.0, 0.0))
ap.add_argument('--power', type=float, nargs=2, default=(1.2, 1.5))
ap.add_argument('--cmaps', nargs=2, default=('green', 'magenta'))
ap.add_argument('--channels', default='together')
ap.add_argument('--page', default='simple', choices=('simple', 'advanced'))
ap.add_argument('--zoom', type=float, default=0.97)
ap.add_argument('--report', default=None)
opt = ap.parse_args()
sys.argv = ['imswitch', '--setup', opt.setup]

import imswitch.__main__ as M
from qtpy import QtCore, QtWidgets

def pump(sec):
    app = QtWidgets.QApplication.instance(); end = time.monotonic() + sec
    while time.monotonic() < end:
        app.processEvents(); time.sleep(0.01)

def visibleTexts():
    """(where, text) for every text a visible widget shows or offers."""
    out = []
    for w in QtWidgets.QApplication.allWidgets():
        vis = w.isVisible()
        name = type(w).__name__
        if w.isWindow() and w.windowTitle():
            out.append((vis, name + '.windowTitle', w.windowTitle()))
        if w.toolTip():
            out.append((vis, name + '.toolTip', w.toolTip()))
        if isinstance(w, (QtWidgets.QLabel, QtWidgets.QAbstractButton)):
            out.append((vis, name + '.text', w.text()))
        if isinstance(w, QtWidgets.QLineEdit):
            out.append((vis, name + '.text', w.text())); out.append((vis, name + '.placeholder', w.placeholderText()))
        if isinstance(w, QtWidgets.QComboBox):
            for i in range(w.count()):
                out.append((vis, name + '.item', w.itemText(i)))
        if isinstance(w, QtWidgets.QDockWidget):
            out.append((vis, name + '.title', w.windowTitle()))
        if isinstance(w, QtWidgets.QTabBar):
            for i in range(w.count()):
                out.append((vis, name + '.tab', w.tabText(i)))
        if (isinstance(w, QtWidgets.QAbstractItemView) and w.model() is not None
                and not isinstance(w.model(), QtWidgets.QFileSystemModel)):
            m = w.model()
            def walk(parent, depth=0):
                if depth > 3: return
                try:
                    ncol = max(1, m.columnCount(parent))
                except TypeError:
                    ncol = 1
                for r in range(min(200, m.rowCount(parent))):
                    for c in range(ncol):
                        idx = m.index(r, c, parent)
                        for role in (QtCore.Qt.DisplayRole, QtCore.Qt.ToolTipRole):
                            d = m.data(idx, role)
                            if d is not None:
                                out.append((vis, name + '.model', str(d)))
                    walk(m.index(r, 0, parent), depth + 1)
            walk(QtCore.QModelIndex())
        if isinstance(w, QtWidgets.QMenu):
            for a in w.actions():
                out.append((vis, 'QMenu.action', a.text()))
        if isinstance(w, (QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit)):
            out.append((vis, name + '.plain', w.toPlainText()))
        if isinstance(w, QtWidgets.QStatusBar):
            out.append((vis, 'QStatusBar.message', w.currentMessage()))
    return out

orig = M.launchApp
def launch(app, mainView, ctrls):
    ctrls = list(ctrls)
    def go():
        rep = {}
        try:
            im = [c for c in ctrls if type(c).__name__ == 'ImConMainController'][0]
            C = im.controllers
            comm = im._ImConMainController__commChannel
            view = im._ImConMainController__mainView
            pump(2)
            # Lasers: power and on, through the Laser panel's own controls.
            lw = C['Laser']._widget
            for name, p in zip(('488 nm', '640 nm'), opt.power):
                lw.setValue(name, p)
                lw.setLaserActive(name, True)
            pump(0.5)
            # Scan panel: acquisition page, region, pixel, dwell, one channel per laser.
            sc = C['Scan']
            sc.applyAcquisitionPlan(centres_um={'Galvo X': opt.centre[0], 'Galvo Y': opt.centre[1]},
                                    length_um=opt.size[0], step_um=opt.step, dwell_s=opt.dwell,
                                    lasers=['488 nm'])
            state = sc._simple()
            plan = state['acquisition']
            regions = dict(plan.regions)
            regions['Galvo Y'] = dataclasses.replace(regions['Galvo Y'], length_um=opt.size[1])
            sc._onAcquisitionEdited(dataclasses.replace(plan, regions=regions,
                                                        channels=(('488 nm', '640 nm'),) if opt.channels == 'together' else (('488 nm',), ('640 nm',))))
            pump(1.0)
            # Show the Scan tab of the right-hand dock group.
            view.showPanel('Scan')
            pump(0.5)
            ended = []
            comm.sigScanEnded.connect(lambda: ended.append(time.monotonic()))
            if opt.page == 'advanced':
                # The panel header's Simple | Advanced switch: the same scan on the Advanced panel.
                adv = [b for b in view.findChildren(QtWidgets.QPushButton) if b.text() == 'Advanced' and b.isVisible()]
                print('ADVANCED buttons', len(adv), flush=True)
                adv[0].click()
                pump(1.5)
                print('PAGE', sc.scanPage(), flush=True)
                runText = 'Run Scan'
            else:
                runText = 'Start'
            start = [b for b in view.findChildren(QtWidgets.QPushButton) if b.text() == runText and b.isVisible()]
            print('START buttons', len(start), flush=True)
            t0 = time.monotonic()
            start[0].click()
            while not ended and time.monotonic() - t0 < 300:
                pump(0.2)
            print('scan ended' if ended else 'scan TIMEOUT', round(time.monotonic() - t0, 1), flush=True)
            pump(2)
            iv = C['Image']
            iv.autoLevels()
            pump(0.5)
            nv = iv._widget.napariViewer
            layers = [l.name for l in nv.layers]
            print('LAYERS', layers, flush=True)
            imgs = [l for l in nv.layers if getattr(l, 'data', None) is not None and l.__class__.__name__ == 'Image' and l.visible]
            for l in nv.layers:
                print(' layer', l.name, type(l).__name__, getattr(l, 'data', None).shape if hasattr(getattr(l, 'data', None), 'shape') else '', l.visible, getattr(l, 'colormap', None) and l.colormap.name, getattr(l, 'contrast_limits', None), flush=True)
            rep['layers'] = layers
            rep['_postscan'] = True
            rep['lasers'] = {n: (C['Laser'].getLaserActive(n), C['Laser'].getLaserValue(n)) for n in C['Laser'].getLaserNames()}
            print('LASERS', rep['lasers'], flush=True)
            # colour + blending per channel layer
            chan = [l for l in imgs]
            for l, cm in zip(chan, opt.cmaps):
                l.colormap = cm
                l.blending = 'additive'
            if chan:
                nv.reset_view()
                nv.camera.zoom = nv.camera.zoom * opt.zoom
                nv.layers.selection.active = chan[-1]
            pump(3)
            texts = visibleTexts()
            bad = [(v, w, t) for v, w, t in texts if 'mock' in str(t).lower()]
            rep['mock_hits'] = bad
            rep['n_texts'] = len(texts)
            for l in nv.layers:
                if 'mock' in l.name.lower(): bad.append((True, 'napari layer', l.name))
            print('MOCK HITS', json.dumps(bad, indent=0), flush=True)
            # dialogs / extra windows on screen
            tops = [(type(w).__name__, w.windowTitle()) for w in QtWidgets.QApplication.topLevelWidgets() if w.isVisible()]
            print('VISIBLE TOP-LEVELS', tops, flush=True)
            rep['toplevels'] = tops
            # What the Scan panel's value fields hold, and whether they are on screen.
            fields = []
            for w in view.findChildren(QtWidgets.QWidget):
                if not w.isVisible() or not isinstance(w, (QtWidgets.QAbstractSpinBox, QtWidgets.QLineEdit, QtWidgets.QCheckBox, QtWidgets.QLabel)):
                    continue
                anc = w.parentWidget(); inScan = False
                while anc is not None:
                    if anc is sc._widget or anc is getattr(sc, '_panel', None):
                        inScan = True; break
                    anc = anc.parentWidget()
                if not inScan:
                    continue
                txt = w.text() if hasattr(w, 'text') else ''
                if isinstance(w, QtWidgets.QAbstractSpinBox):
                    txt = w.text()
                g = w.mapTo(mainView, QtCore.QPoint(0, 0))
                vr = w.visibleRegion().boundingRect()
                fields.append((type(w).__name__, txt, g.x(), g.y(), w.width(), vr.width()))
            rep['scan_fields'] = fields
            for f in fields:
                print('FIELD', f, flush=True)
            mainView.grab().save(opt.out)
            print('saved', opt.out, mainView.size(), flush=True)
            if opt.report:
                json.dump(rep, open(opt.report, 'w'), indent=1, default=str)
        except Exception:
            import traceback; traceback.print_exc()
        QtWidgets.QApplication.quit()
    QtCore.QTimer.singleShot(6000, go)
    return orig(app, mainView, ctrls)
M.launchApp = launch
M.main()
