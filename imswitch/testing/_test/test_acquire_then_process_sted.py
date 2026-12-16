"""STED demo: record point scans of the virtual vimentin with the galvos and the
APD, open a recording in ImProcess -- one run of the real program.

Known without any processing: the scan grid (what the Scan panel planned: 15 um
in steps of 0.138 um, so 109 x 109 pixels), the APD's counts (Poisson, so two
scans of the same field are two noisy looks at one structure) and what the
depletion laser does (switching 775 nm on: fewer counts from the same vimentin). The setup's ``processing``
block offers MoNaLISA and view-only only; view-only is what applies to a
scanned image.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

EXC, STED = '640 (EXC)', '775 (STED)'
SCRIPT = '''
import h5py
import numpy as np
from scipy import ndimage
from imswitch.testing.improcess import ImProcess
from imswitch.testing._test._acquire_then_process import correlation, newestRecording

APD, EXC, STED = 'APD', '640 (EXC)', '775 (STED)'
signals = api.imcontrol.signals()
scanPanel = rig.controllers['imcontrol'].controllers['Scan']     # no script API to plan a scan yet

# -- acquire: three scans of the same field, two confocal and one with depletion --
api.imcontrol.setRecFileFormat('HDF5')
api.imcontrol.setDetectorToRecord(APD)
api.imcontrol.setRecModeScanOnce()
api.imcontrol.setLaserActive(EXC, True)
api.imcontrol.setLaserValue(EXC, 5)
rig.onGui(lambda: scanPanel.applyAcquisitionPlan(lasers=[EXC]))
scan = api.imcontrol.getScanParameters()['analogParameterDict']


def record(name):
    api.imcontrol.setRecFilename(name)
    callAndWaitForSignal(signals.recordingEnded, api.imcontrol.startRecording, timeout=120)
    path = newestRecording(api, name + '*', APD)
    with h5py.File(path, 'r') as file:
        data = file[APD + '/data'][...]
        axes = file[APD + '/data'].attrs.get('axes')
        elementSize = list(file[APD + '/data'].attrs.get('element_size_um'))
    return path, data, axes, elementSize


pathA, confA, axes, elementSize = record('confocal_a')
pathB, confB, _, _ = record('confocal_b')
rig.onGui(lambda: scanPanel.applyAcquisitionPlan(lasers=[EXC, STED]))
api.imcontrol.setLaserActive(STED, True)
api.imcontrol.setLaserValue(STED, 5)
withSted = api.imcontrol.getScanParameters()['digitalParameterDict']['linestep_enable']
pathS, sted, _, _ = record('sted')
api.imcontrol.setLaserActive(STED, False)
api.imcontrol.setLaserActive(EXC, False)


# -- view: the ImProcess window --------------------------------------------------
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
ip.selectReconstructor('view-only')
current = ip.open(pathA)
result = ip.result()
shown = ip.viewerLayers()
sameAsFile = bool(np.array_equal(ip.data(), confA))
rig.screenshot('sted_confocal_in_improcess')

rig.report(
    scan={key: scan[key] for key in ('axis_length', 'axis_step_size')}, withSted=withSted,
    shapes=[list(a.shape) for a in (confA, confB, sted)], axes=str(axes), elementSize=elementSize,
    current=current, result=result, shown=shown, sameAsFile=sameAsFile, viewerAxes=ip.viewerAxes(),
    meanConfocal=float(confA.mean()), meanSted=float(sted.mean()),
    maxConfocal=int(confA.max()), dtype=str(confA.dtype),
    repeatCorrelation=correlation(confA, confB),
    confocalVsSted=correlation(confA, sted),
    # the vimentin is a structure, not noise: smoothing makes two looks agree better
    smoothedRepeat=correlation(ndimage.gaussian_filter(confA.squeeze().astype(float), 2),
                               ndimage.gaussian_filter(confB.squeeze().astype(float), 2)),
    shuffled=correlation(confA, np.roll(confB, 37, axis=-1)),
)
'''


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('sted'), demo='sted')


def test_a_recorded_point_scan_opens_in_improcess_on_the_scan_grid(r):
    # The scan the Scan panel planned: 15 um in steps of 0.138 um, X and Y.
    assert r['scan']['axis_length'][:2] == [15.042, 15.042]
    assert r['scan']['axis_step_size'][:2] == [0.138, 0.138]
    assert r['shapes'] == [[1, 109, 109]] * 3
    assert r['axes'] == 'TYX'
    assert r['elementSize'] == pytest.approx([1.0, 0.138, 0.138])

    # ImProcess reads the grid and the pixel size (um) from the recording.
    assert r['current']['dataset'] == 'APD'
    assert r['current']['shape'] == [1, 109, 109]
    assert r['current']['axes'] == ['T', 'Y', 'X']
    assert r['current']['scales'][1:] == pytest.approx([0.138, 0.138])
    assert r['current']['unit'] == 'um'

    # View only shows it untouched, at the physical scale.
    assert r['result']['type'] == 'ViewOnlyResult' and r['result']['kind'] == 'image'
    assert r['result']['shape'] == [1, 109, 109]
    assert r['result']['scales'][1:] == pytest.approx([0.138, 0.138])
    assert r['sameAsFile']
    assert len(r['shown']) == 1 and r['shown'][0]['type'] == 'Image'
    assert r['shown'][0]['shape'] == [1, 109, 109]
    assert r['shown'][0]['scale'][1:] == pytest.approx([0.138, 0.138])
    assert r['viewerAxes'][-2:] == ['Y', 'X']


def test_the_scan_sees_the_vimentin_and_not_just_noise(r):
    # Counts well above the 250 / s dark counts of the APD (about 0.005 per pixel).
    assert r['meanConfocal'] > 1.0 and r['maxConfocal'] > 20
    # Two looks at one structure agree; the same image shifted does not.
    assert r['repeatCorrelation'] > 0.7
    assert r['shuffled'] < 0.5 * r['repeatCorrelation']
    assert r['smoothedRepeat'] > r['repeatCorrelation']


def test_the_depletion_laser_changes_the_scan_but_not_the_sample(r):
    assert r['withSted'] == {EXC: [True], STED: [True]}
    # Same vimentin ...
    assert r['confocalVsSted'] > 0.7
    # ... but fewer photons: measured 0.71 of the confocal mean (8.5 against 12.0 counts).
    assert 0.55 < r['meanSted'] / r['meanConfocal'] < 0.85
    # Not asserted, measured: at 0.138 um per pixel the image is not visibly sharper
    # (high-pass contrast 0.754 confocal, 0.754 STED). The depletion shows in the
    # counts only; whether the mock should narrow the spot at this sampling is open.

