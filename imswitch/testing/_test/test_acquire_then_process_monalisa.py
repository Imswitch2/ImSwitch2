"""MoNaLISA demo: record one scan of the foci lattice over the virtual
mitochondria, open the recording in ImProcess and reconstruct it with the
MoNaLISA reconstructor the setup's ``processing`` block configures -- one run
of the real program.

What is known without the reconstruction: the scan (18 x 18 steps of 40 nm
over one 0.72 um lattice period), the camera pixel (75 nm, so the lattice is
9.6 px), and the sample itself as a widefield image -- a scan over one whole
period lights every point equally, so the sum of the raw frames is the
sample at camera resolution. The reconstruction must agree with all three.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

ROI = 256                      # camera pixels: 19.2 um, 26.7 lattice periods
SCRIPT = '''
import h5py
import numpy as np
from scipy import ndimage
from imswitch.testing.improcess import ImProcess
from imswitch.testing._test._acquire_then_process import correlation, newestRecording

CAMERA, ROI = 'Camera', %(roi)d

# -- acquire -------------------------------------------------------------------
signals = api.imcontrol.signals()
api.imcontrol.setDetectorROI(CAMERA, (0, 0), (ROI, ROI))
# A scripted recording sets the trigger itself (tutorial scanning/02).
api.imcontrol.setDetectorParameter(CAMERA, 'Trigger source', 'External "frame-trigger"')
# The published rsEGFP2 settings the setup's comment names; lasers start at 0.
for laser, percent in (('405 (ON)', 30), ('488 (OFF)', 15), ('488 (EXC)', 10)):
    api.imcontrol.setLaserPowerSetting(laser, percent, context='scan')
scan = api.imcontrol.getScanParameters()['analogParameterDict']
api.imcontrol.setRecFileFormat('HDF5')
api.imcontrol.setDetectorToRecord(CAMERA)
api.imcontrol.setRecModeScanOnce()
api.imcontrol.setRecFilename('mito')
callAndWaitForSignal(signals.recordingEnded, api.imcontrol.startRecording, timeout=120)
path = newestRecording(api, 'mito*', CAMERA)
with h5py.File(path, 'r') as file:
    raw = file[CAMERA + '/data'][...]
widefield = raw.sum(axis=0, dtype=float)

# -- reconstruct ----------------------------------------------------------------
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
offered, active = ip.reconstructors(), ip.activeReconstructor()
current = ip.open(path)
listedAfterOpen = len(ip.results())
ip.selectReconstructor('monalisa')
made = ip.reconstruct()
image = ip.data()
quantities = ip.table()
layers = ip.viewerLayers()
rig.screenshot('monalisa_reconstructed')
np.save('/tmp/atp/mon_image.npy', image); np.save('/tmp/atp/mon_wf.npy', widefield); np.save('/tmp/atp/mon_raw0.npy', raw[:40])

# The reconstruction at camera resolution, against the widefield image.
small = ndimage.zoom(ndimage.gaussian_filter(image, 1.5), ROI / image.shape[0], order=1)
small = small[:ROI, :ROI]
inner = (slice(16, ROI - 16), slice(16, ROI - 16))
blurred = ndimage.gaussian_filter(image, 4.0)
rig.report(
    path=path, scan={key: scan[key] for key in ('axis_length', 'axis_step_size')},
    frames=list(raw.shape), offered=offered, active=active, current=current,
    listedAfterOpen=listedAfterOpen, made=made, layers=layers,
    viewerAxes=ip.viewerAxes(), quantities={k: [str(x) for x in v] for k, v in quantities.items()},
    smallShape=list(small.shape),
    agreement=correlation(small[inner], widefield[inner]),
    flippedX=correlation(small[inner], widefield[:, ::-1][inner]),
    flippedY=correlation(small[inner], widefield[::-1][inner]),
    transposed=correlation(small[inner], widefield.T[inner]),
    # Finer than the camera: detail the widefield-resolution blur does not have.
    fineDetail=float((image - blurred)[40:-40, 40:-40].std() / image[40:-40, 40:-40].std()),
    finite=float(np.isfinite(image).mean()),
)
''' % {'roi': ROI}


def test_a_recorded_scan_reconstructs_to_the_mitochondria_at_the_scan_step(tmp_path):
    r = story(SCRIPT, tmp_path, demo='monalisa')

    # The acquisition: 18 x 18 steps of 40 nm over one lattice period, one frame each.
    assert r['scan']['axis_length'][:2] == [0.72, 0.72]
    assert r['scan']['axis_step_size'][:2] == [0.04, 0.04]
    assert r['frames'] == [324, ROI, ROI]

    # ImProcess: the setup's processing block offers MoNaLISA first and starts with it.
    assert r['offered'] == ['monalisa', 'view-only']
    assert r['active'] == 'monalisa'
    assert r['current']['dataset'] == 'Camera'
    assert r['current']['shape'] == [324, ROI, ROI]
    # Opening raw data with a real reconstructor active reconstructs nothing yet.
    assert r['listedAfterOpen'] == 0

    # One result: a 2-D image on the scan grid, in nm.
    assert len(r['made']) == 1
    made = r['made'][0]
    assert made['type'] == 'MonalisaResult' and made['kind'] == 'image'
    assert made['axes'] == ['Y', 'X']
    assert made['unit'] == 'nm'
    assert made['scales'] == pytest.approx([40.0, 40.0], rel=0.002)
    # 256 px / 9.6 px per period = 26.7 periods of 18 steps each.
    expected = ROI / 9.6 * 18
    assert made['shape'][0] == made['shape'][1]
    assert made['shape'][0] == pytest.approx(expected, abs=18)
    assert r['finite'] == 1.0

    # The viewer shows the reconstruction (and holds its background layer, hidden).
    visible = [layer for layer in r['layers'] if layer['visible']]
    assert len(visible) == 1 and visible[0]['name'].endswith('_reconstruction')
    assert visible[0]['shape'] == made['shape']
    assert visible[0]['scale'] == pytest.approx(made['scales'])
    assert r['viewerAxes'] == ['Y', 'X']

    # It is the sample, where and how the camera saw it, and finer.
    assert r['agreement'] > 0.8
    assert max(r['flippedX'], r['flippedY'], r['transposed']) < 0.3
    assert r['fineDetail'] > 0.3
