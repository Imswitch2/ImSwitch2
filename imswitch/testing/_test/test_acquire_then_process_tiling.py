"""Widefield demo: a 2x2 tiling from the Tiling panel, its stitched mosaic checked
against its own tiles, and the saved mosaic opened in ImProcess -- one run of the
real program.

The grid is the ground truth: 15 um steps over a 1024 px (30.7 um) field at 0.03 um
per pixel give tiles 500 px apart that overlap by 524 px, so the mosaic is
500 + 1024 = 1524 px each way, and the stage has to visit (0|15, 0|15) um. The
virtual cell is the same wherever the stage looks, so neighbouring tiles must
agree on their shared strip.

The virtual stage moves the specimen under the camera (docs/virtual-microscope.rst):
a +X move shifts the cell toward -X in the image. The tiling panel's Orientation has
to say so (Flip X, Flip Y); the shipped widefield setup does not, so the story tiles
twice, first as the setup ships and then with the flips a user sets.

The Tiling panel's settings have no script API yet (only start, stop, status,
folder and stitched image); the script sets them in the widget on the GUI thread.
Saving the tiling as HDF5 or Zarr (today: OME-TIFF tiles + mosaic) is a maintainer
request in another thread and is not tested here.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

STEP_UM, PIXEL_UM, FIELD_PX = 15.0, 0.03, 1024
STEP_PX = round(STEP_UM / PIXEL_UM)            # 500
MOSAIC_PX = STEP_PX + FIELD_PX                 # 1524

SCRIPT = '''
import json
import os
import threading
import time
import numpy as np
import tifffile
from imswitch.testing.improcess import ImProcess
from imswitch.testing._test._acquire_then_process import correlation

STAGE, STEP_UM, PIXEL_UM = 'Stage XY', %(step)r, 0.03

# -- acquire: the Tiling panel -------------------------------------------------
panel = rig.controllers['imcontrol'].controllers['Tiling']._widget


def configure():
    panel.squareLockCheck.setChecked(False)
    panel.nTilesXSpinbox.setValue(2)
    panel.nTilesYSpinbox.setValue(2)
    panel.tileStepSpinbox.setValue(STEP_UM)
    panel.saveTilesCheck.setChecked(True)
    panel.buildOverviewCheck.setChecked(True)
    panel.registerTilesCheck.setChecked(False)     # the mosaic must come from the stage alone
rig.onGui(configure)
api.imcontrol.setLaserActive('640', True)
api.imcontrol.setLaserValue('640', 5)
api.imcontrol.setDetectorParameter('Camera', 'exposure', 50)


def layout(manifest):
    # Where each tile sits in the mosaic: the manifest's pixel positions are relative to
    # the first tile and negative where the orientation grows the mosaic backwards.
    raw = {tuple(t['grid']): [int(round(v)) for v in t['pixel_xy']] for t in manifest['tiles']}
    x0, y0 = min(p[0] for p in raw.values()), min(p[1] for p in raw.values())
    return {grid: (px - x0, py - y0) for grid, (px, py) in raw.items()}


def agreement(manifest, tiles):
    # Correlation of every pair of tiles the layout makes touch, on the strip the
    # layout says they share. The layout is the manifest's, not an assumption.
    placed = layout(manifest)
    found = {}
    for a in tiles:
        for b in tiles:
            if a >= b:
                continue
            (ax, ay), (bx, by) = placed[a], placed[b]
            h, w = tiles[a].shape
            x0, x1 = max(ax, bx), min(ax, bx) + w
            y0, y1 = max(ay, by), min(ay, by) + h
            if x1 - x0 >= 100 and y1 - y0 >= 100:
                found[f'{a[0]}{a[1]}-{b[0]}{b[1]}'] = correlation(
                    tiles[a][y0 - ay:y1 - ay, x0 - ax:x1 - ax],
                    tiles[b][y0 - by:y1 - by, x0 - bx:x1 - bx])
    return found


def tile():
    visited, watching = set(), [True]

    def watch():
        while watching[0]:
            position = api.imcontrol.getPositionerPositions()[STAGE]
            visited.add((round(position['X'], 1), round(position['Y'], 1)))
            time.sleep(0.03)
    watcher = threading.Thread(target=watch)
    watcher.start()
    api.imcontrol.startTiling()
    runningAtOnce = api.imcontrol.isTilingRunning()
    rig.waitUntil(lambda: not api.imcontrol.isTilingRunning(), timeout=120, what='the tiling to end')
    watching[0] = False
    watcher.join()
    mosaic = api.imcontrol.getStitchedImage()
    folder = api.imcontrol.getLastTilingFolder()
    manifest = json.load(open(os.path.join(folder, 'tiles.json')))
    tiles = {tuple(t['grid']): tifffile.imread(os.path.join(folder, t['filename']))
             for t in manifest['tiles']}
    placed = layout(manifest)
    return dict(
        mosaic=mosaic, folder=folder, manifest=manifest, tiles=tiles,
        report=dict(
            runningAtOnce=runningAtOnce, visited=sorted(visited),
            endPosition=api.imcontrol.getPositionerPositions()[STAGE],
            mosaicShape=list(mosaic.shape),
            savedShape=list(tifffile.imread(os.path.join(folder, 'mosaic_Camera.ome.tiff')).shape),
            manifest={k: v for k, v in manifest.items() if k != 'tiles'},
            grids=sorted(tiles), stagePositions=sorted(tuple(t['stage_um']) for t in manifest['tiles']),
            pixelXy=sorted(tuple(t['pixel_xy']) for t in manifest['tiles']),
            tileShapes=sorted({tuple(t.shape) for t in tiles.values()}),
            files=sorted(os.listdir(folder)),
            agreement=agreement(manifest, tiles),
            inPlace={f'{x}{y}': correlation(mosaic[py:py + %(field)d, px:px + %(field)d], tiles[(x, y)])
                     for (x, y), (px, py) in placed.items()},
            mosaicStd=float(mosaic.std()), mosaicMean=float(mosaic.mean()),
            mosaicEmptyFraction=float((mosaic <= 0).mean()),
            tileBright=[float(np.percentile(t, 99.9)) / max(float(np.percentile(t, 5)), 1.0)
                        for t in tiles.values()],
        ))


# First as the shipped setup has it, then as a user sets the orientation.
asShipped = tile()
orientationShipped = rig.onGui(panel.getTileOrientation)
rig.onGui(lambda: (panel.flipXCheck.setChecked(True), panel.flipYCheck.setChecked(True)))
flipped = tile()
api.imcontrol.setLaserActive('640', False)

# -- process: the saved run in the ImProcess window -----------------------------
# A tiling folder opens as one run through the Tiling mosaic reconstructor (a file of
# the folder, the mosaic included, opens the run, not the image).
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
ip.loadReconstructor('tiling-mosaic')
ip.selectReconstructor('tiling-mosaic')
current = ip.open(os.path.join(flipped['folder'], 'tiles.json'))
made = ip.reconstruct(timeout=120)
offline = ip.data()
layers = ip.viewerLayers()
rig.screenshot('tiling')
mosaic, tiles = flipped['mosaic'], flipped['tiles']
placed = layout(flipped['manifest'])
rig.report(
    shipped=asShipped['report'], orientationShipped=orientationShipped,
    flipped=flipped['report'],
    current=current, made=made, layers=layers, offlineShape=list(offline.shape),
    offlineVsLive=correlation(offline[:%(crop)d, :%(crop)d], mosaic[:%(crop)d, :%(crop)d]),
    offlineInPlace={f'{x}{y}': correlation(offline[py:py + %(field)d, px:px + %(field)d], tiles[(x, y)])
                    for (x, y), (px, py) in placed.items()},
)
''' % {'step': STEP_UM, 'field': FIELD_PX, 'crop': MOSAIC_PX - 10}


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('tiling'), demo='widefield')


def test_the_stage_visits_every_tile_and_returns(r):
    run = r['flipped']
    assert run['runningAtOnce'] is True
    assert {(0.0, 0.0), (15.0, 0.0), (0.0, 15.0), (15.0, 15.0)} <= {tuple(p) for p in run['visited']}
    assert max(abs(v) for p in run['visited'] for v in p) <= STEP_UM + 0.1   # never off the grid
    assert run['endPosition'] == {'X': 0.0, 'Y': 0.0}
    assert run['manifest']['completed'] is True
    assert run['manifest']['tile_step_um'] == STEP_UM
    assert run['manifest']['xy_positioner'] == 'Stage XY'
    assert run['manifest']['orientation'] == {'flip_x': True, 'flip_y': True, 'swap_axes': False}
    assert [tuple(g) for g in run['grids']] == [(0, 0), (0, 1), (1, 0), (1, 1)]
    assert sorted(tuple(p) for p in run['stagePositions']) == [(0.0, 0.0), (0.0, 15.0), (15.0, 0.0), (15.0, 15.0)]


def test_the_mosaic_is_the_grid_plus_one_field_and_was_saved(r):
    run = r['flipped']
    assert run['mosaicShape'] == [MOSAIC_PX, MOSAIC_PX]
    assert run['savedShape'] == run['mosaicShape']
    assert [tuple(s) for s in run['tileShapes']] == [(FIELD_PX, FIELD_PX)]
    assert run['manifest']['pixel_size_um'] == {'y': PIXEL_UM, 'x': PIXEL_UM}
    assert 'mosaic_Camera.ome.tiff' in run['files'] and 'tiles.json' in run['files']
    assert sum(name.startswith('tile_') for name in run['files']) == 4
    # The tiles are laid STEP_PX apart (mirrored, the stage moves the specimen).
    xs = sorted({p[0] for p in run['pixelXy']})
    ys = sorted({p[1] for p in run['pixelXy']})
    assert [b - a for a, b in zip(xs, xs[1:])] == [STEP_PX] and [b - a for a, b in zip(ys, ys[1:])] == [STEP_PX]
    assert len(run['pixelXy']) == 4


def test_neighbouring_tiles_agree_on_the_strip_the_layout_says_they_share(r):
    agreement = r['flipped']['agreement']
    # Four edge neighbours (300 px strips) and two diagonals (300 x 300 corners).
    assert len(agreement) == 6, agreement
    assert min(agreement.values()) > 0.8, agreement


def test_the_mosaic_looks_like_the_cell_and_like_its_tiles(r):
    run = r['flipped']
    # (0.75 at the weakest tile on the spread cells, whose large smooth structure correlates less
    # under the camera noise than the old small cells did: 0.9)
    assert min(run['inPlace'].values()) > 0.7, run['inPlace']
    # Structure everywhere, not a flat or half-empty canvas.
    assert run['mosaicEmptyFraction'] < 0.01
    assert run['mosaicStd'] > 0.2 * run['mosaicMean']
    assert min(run['tileBright']) > 1.5       # (weakest tile 2.2 on the spread cells; 3+ on the old ones)


def test_improcess_stitches_the_saved_run_to_the_same_mosaic(r):
    current = r['current']
    assert current['dataset'] == 'tiling-manifest' and current['path'].endswith('tiles.json')
    assert len(r['made']) == 1
    mosaic = r['made'][0]
    assert mosaic['type'] == 'TilingMosaicResult' and mosaic['kind'] == 'image'
    # The offline pass refines the stage positions by cross-correlation; the camera noise moves a
    # tile by a pixel or two from run to run (observed up to 2 px per side), the exact stage does not.
    assert mosaic['shape'] == r['offlineShape']
    assert all(MOSAIC_PX <= n <= MOSAIC_PX + 4 for n in mosaic['shape']), mosaic['shape']
    assert mosaic['axes'] == ['Y', 'X']
    assert mosaic['scales'] == pytest.approx([PIXEL_UM, PIXEL_UM])
    assert mosaic['unit'] in ('um', 'µm')
    assert [layer['shape'] for layer in r['layers'] if layer['type'] == 'Image'] == [mosaic['shape']]
    assert r['layers'][0]['scale'] == pytest.approx([PIXEL_UM, PIXEL_UM])
    # Offline stitching of the same tiles reproduces the live mosaic and puts each tile where it was.
    assert r['offlineVsLive'] > 0.9, r['offlineVsLive']
    assert min(r['offlineInPlace'].values()) > 0.7, r['offlineInPlace']


# The virtual stage moves the specimen under the camera (+15 um X shifts the cell 500 px
# toward -X), like a real stage under a fixed camera; the shipped setup says so with
# flipTileAxisX/Y. Without them neighbouring tiles correlate at ~0 (measured), with 0.99.
def test_the_shipped_widefield_setup_tiles_the_cell_without_the_user_setting_an_orientation(r):
    run = r['shipped']
    assert min(run['agreement'].values()) > 0.8, (r['orientationShipped'], run['agreement'])
