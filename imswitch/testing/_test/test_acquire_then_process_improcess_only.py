"""ImProcess alone (no microscope): open a file, chain two processors, save
the result in every format, open what was saved -- one run of the real program.

The file is synthesised so that the answer is known: four beads that move
2 px per frame along X. Copy this test for a new processor: make data whose
answer you know, run the processor through its panel, report numbers.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

SCRIPT = '''
import os
import h5py
import numpy as np
import tifffile
from imswitch.testing.improcess import ImProcess

FRAMES, STEP_PX, PIXEL_UM = 6, 2.0, 0.1
BEADS = [(20, 30), (60, 90), (75, 40), (40, 64)]                 # (y, x) in frame 0

rng = np.random.default_rng(1)
yy, xx = np.mgrid[:96, :128]
stack = []
for t in range(FRAMES):
    image = np.full((96, 128), 100.0)
    for y, x in BEADS:
        image += 2000 * np.exp(-((yy - y) ** 2 + (xx - x - STEP_PX * t) ** 2) / (2 * 2.0 ** 2))
    stack.append(rng.poisson(image))
stack = np.array(stack, dtype=np.uint16)
source = os.path.join(rig.folder, 'beads.ome.tiff')
tifffile.imwrite(source, stack, metadata={
    'axes': 'TYX', 'PhysicalSizeX': PIXEL_UM, 'PhysicalSizeXUnit': 'um',
    'PhysicalSizeY': PIXEL_UM, 'PhysicalSizeYUnit': 'um'})

ip = ImProcess(rig)
offered = ip.reconstructors()
ip.selectReconstructor('view-only')
current = ip.open(source)
opened = ip.result()
sameAsFile = bool(np.array_equal(ip.data(), stack))

# Two processors, the second on the output of the first.
corrected = ip.runProcessor('drift-correct')[0]
drift = ip.attribute('drift_xy')                                  # (dy, dx) per frame
projected = ip.runProcessor('projection', {'Mode': 'max'})[0]
image = ip.data()
peaks = [float(image[y, x]) for y, x in BEADS]
# Uncorrected, the max projection smears every bead along X: 10 px further on
# it is still bright. Corrected, it is background there.
smeared = float(stack.max(axis=0)[BEADS[0][0], BEADS[0][1] + 10])
clean = float(image[BEADS[0][0], BEADS[0][1] + 10])

# Save the projection in each format and open what was written.
reopened = {}
for suffix in ('tiff', 'hdf5', 'zarr'):
    path = ip.save(projected['name'], os.path.join(rig.folder, 'projection.' + suffix))
    entry = ip.open(path)
    entry['result'] = ip.result()
    entry['maxDifference'] = float(np.abs(ip.data().astype(float) - image).max())
    reopened[suffix] = entry

# A result type with more than pixels keeps it in the file.
stackFile = ip.save(corrected['name'], os.path.join(rig.folder, 'corrected.hdf5'))
with h5py.File(stackFile, 'r') as file:
    savedDrift = file['drift_xy'][...]
    savedShape = list(file['data'].shape)

rig.screenshot('improcess_only')
rig.report(offered=offered, current=current, opened=opened, sameAsFile=sameAsFile,
           corrected=corrected, drift=drift.tolist(), projected=projected, peaks=peaks,
           smeared=smeared, clean=clean, reopened=reopened,
           savedDrift=savedDrift.tolist(), savedShape=savedShape,
           listed=[entry['name'] for entry in ip.results()], layers=ip.viewerLayers())
'''


def test_two_chained_processors_then_save_and_reopen_in_every_format(tmp_path):
    r = story(SCRIPT, tmp_path, modules=['improcess'])

    # Without a setup, ImProcess offers View only; the OME metadata gives axes and scale.
    assert r['offered'] == ['view-only']
    assert r['current']['shape'] == [6, 96, 128]
    assert r['current']['axes'] == ['T', 'Y', 'X']
    assert r['current']['scales'][1:] == pytest.approx([0.1, 0.1])
    assert r['current']['unit'] == 'um'
    assert r['opened']['type'] == 'ViewOnlyResult' and r['sameAsFile']

    # Drift Correction recovers the 2 px per frame along X, nothing along Y.
    assert r['corrected']['shape'] == [6, 96, 128] and r['corrected']['axes'] == ['T', 'Y', 'X']
    for frame, (dy, dx) in enumerate(r['drift']):
        assert dx == pytest.approx(-2.0 * frame, abs=0.3), r['drift']
        assert dy == pytest.approx(0.0, abs=0.5), r['drift']

    # The projection of the corrected stack: T is gone, the beads are points again.
    assert r['projected']['type'] == 'ProjectionResult'
    assert r['projected']['shape'] == [96, 128] and r['projected']['axes'] == ['Y', 'X']
    assert r['projected']['scales'] == pytest.approx([0.1, 0.1])
    assert r['projected']['unit'] == 'um'
    assert min(r['peaks']) > 1500
    assert r['smeared'] > 1500 and r['clean'] < 250

    # Saved and opened again: the same pixels, axes and physical scale in each format.
    assert set(r['reopened']) == {'tiff', 'hdf5', 'zarr'}
    for suffix, entry in r['reopened'].items():
        assert entry['shape'] == [96, 128], suffix
        assert entry['axes'] == ['Y', 'X'], suffix
        assert entry['scales'] == pytest.approx([0.1, 0.1]), suffix
        assert entry['unit'] == 'um', suffix
        assert entry['maxDifference'] == 0.0, suffix
        assert entry['result']['type'] == 'ViewOnlyResult', suffix
        assert entry['result']['shape'] == [96, 128], suffix

    assert r['savedShape'] == [6, 96, 128]
    assert r['savedDrift'] == r['drift']

    # Every step is in the results list; the viewer shows the one selected last
    # (the corrected stack, selected to save it).
    assert r['listed'] == [
        'beads.ome.tiff.0', 'beads.ome.tiff (drift-corrected).0',
        'beads.ome.tiff (drift-corrected) (max T-projection).0',
        'projection.tiff.0', 'projection.hdf5.0', 'projection.zarr.0']
    assert [layer['shape'] for layer in r['layers'] if layer['visible']] == [[6, 96, 128]]
