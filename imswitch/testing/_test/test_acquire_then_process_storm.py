"""STORM demo: record a short stack of blinking Alexa 647 on the virtual
tubulin, open it in ImProcess, localize it with the SMLM localizer the setup's
``processing`` block configures and filter the localizations -- one run of the
real program.

Known without the localizer: the camera (0.1 um pixel, a 256 x 256 px ROI, so
a 25.6 um field), the frames (100), the physics of the blinking sample (many
molecules on at the start, fewer as they bleach or switch off) and the sample
itself (the sum of the raw frames is the tubulin at camera resolution).
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

ROI, FRAMES, PIXEL_UM = 256, 100, 0.1
SCRIPT = '''
import h5py
import numpy as np
from scipy import ndimage
from imswitch.testing.improcess import ImProcess
from imswitch.testing._test._acquire_then_process import correlation, newestRecording

CAMERA, ROI, FRAMES = 'Camera', %(roi)d, %(frames)d

# -- acquire: a short stack with the readout laser on and a little activation -------
signals = api.imcontrol.signals()
api.imcontrol.setDetectorROI(CAMERA, (0, 0), (ROI, ROI))
api.imcontrol.setDetectorParameter(CAMERA, 'exposure', 20)          # ms
for laser, value in (('647 (EXC)', 5), ('405 (ACT)', 1)):
    api.imcontrol.setLaserActive(laser, True)
    api.imcontrol.setLaserValue(laser, value)
api.imcontrol.setRecFileFormat('HDF5')
api.imcontrol.setDetectorToRecord(CAMERA)
api.imcontrol.setRecModeSpecFrames(FRAMES)
api.imcontrol.setRecFilename('storm')
callAndWaitForSignal(signals.recordingEnded, api.imcontrol.startRecording, timeout=120)
for laser in ('647 (EXC)', '405 (ACT)'):
    api.imcontrol.setLaserActive(laser, False)
path = newestRecording(api, 'storm', CAMERA)
with h5py.File(path, 'r') as file:
    raw = file[CAMERA + '/data'][...].astype(float)
pixelUm = api.imcontrol.getDetectorPixelSize(CAMERA)                # [Z, Y, X]

# -- localize: the ImProcess window ------------------------------------------------
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
offered, active = ip.reconstructors(), ip.activeReconstructor()
current = ip.open(path)
parameters = ip.parameters()
made = ip.reconstruct(timeout=200)
table = ip.table()
layers = ip.viewerLayers()
renderPanel = ip.renderPanel()
rig.screenshot('storm_localized')

# The localizations as a density image on the camera pixel grid, against the stack.
x, y, frame = table['x_nm'] / 100.0, table['y_nm'] / 100.0, table['frame']
density = np.histogram2d(y, x, bins=ROI, range=[[0, ROI], [0, ROI]])[0]
mean = raw.mean(axis=0)
perFrame = np.bincount(frame, minlength=FRAMES)

# Filter by photons, as the panel does (Property / Mode / Lower).
photonsBefore = table['photons']
cut = float(np.percentile(photonsBefore, 30))
filtered = ip.runProcessor('smlm-filter', {'Property': 'photons', 'Mode': 'bandpass', 'Lower': cut})
kept = ip.table()

rig.report(
    path=path, pixelUm=pixelUm, frames=list(raw.shape), offered=offered, active=active,
    current=current, parameters=parameters, made=made, columns=sorted(table),
    layers=layers, renderPanel=renderPanel,
    xRange=[float(table['x_nm'].min()), float(table['x_nm'].max())],
    yRange=[float(table['y_nm'].min()), float(table['y_nm'].max())],
    frameRange=[int(frame.min()), int(frame.max())],
    firstTen=float(perFrame[:10].mean()), lastTen=float(perFrame[-10:].mean()),
    photonsMedian=float(np.median(photonsBefore)), photonsMin=float(photonsBefore.min()),
    precisionMedian=float(np.median(table['lp_x_nm'])),
    sigmaMedian=float(np.median(table['sigma_x_nm'])),
    finite=bool(all(np.isfinite(v).all() for v in table.values())),
    # The localizations are where the sample is, not just somewhere.
    agreement=correlation(ndimage.gaussian_filter(density, 1.5), ndimage.gaussian_filter(mean, 1.5)),
    flippedX=correlation(ndimage.gaussian_filter(density[:, ::-1], 1.5), ndimage.gaussian_filter(mean, 1.5)),
    flippedY=correlation(ndimage.gaussian_filter(density[::-1], 1.5), ndimage.gaussian_filter(mean, 1.5)),
    transposed=correlation(ndimage.gaussian_filter(density.T, 1.5), ndimage.gaussian_filter(mean, 1.5)),
    cut=cut, filtered=filtered, keptCount=int(len(kept['photons'])), keptMin=float(kept['photons'].min()),
)
''' % {'roi': ROI, 'frames': FRAMES}


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('storm'), demo='storm', timeout=300.0)


def test_a_recorded_stack_is_localized_in_physical_units(r):
    # The recording: 100 frames of the 256 x 256 px ROI, 0.1 um per pixel.
    assert r['frames'] == [FRAMES, ROI, ROI]
    assert r['pixelUm'][1:] == [PIXEL_UM, PIXEL_UM]
    assert r['current']['dataset'] == 'Camera'
    assert r['current']['shape'] == [FRAMES, ROI, ROI]
    assert r['current']['axes'] == ['T', 'Y', 'X']
    assert r['current']['scales'][1:] == pytest.approx([PIXEL_UM, PIXEL_UM])
    assert r['current']['unit'] == 'um'

    # The setup's processing block offers the localizer first and starts with it;
    # it takes the pixel size from the recording.
    assert r['offered'] == ['smlm-localizer', 'view-only']
    assert r['active'] == 'smlm-localizer'
    assert r['parameters']['pixel_size_nm'] is None

    # One localization result, rendered as a preview image on a 10 nm grid.
    assert len(r['made']) == 1
    made = r['made'][0]
    assert made['type'] == 'LocalizationResult' and made['kind'] == 'localization'
    assert made['unit'] == 'nm' and made['scales'] == pytest.approx([10.0, 10.0])
    assert made['axes'] == ['Y', 'X']
    # Measured 36 759 for these 100 frames (about 490 per frame at the start).
    assert 10_000 < made['count'] < 80_000
    assert {'frame', 'x_nm', 'y_nm', 'photons', 'sigma_x_nm', 'sigma_y_nm',
            'lp_x_nm', 'lp_y_nm'} <= set(made['columns'])
    assert set(made['columns']) == set(r['columns'])
    assert r['finite']

    # Every localization lies inside the 25.6 um field and in a recorded frame.
    field = ROI * PIXEL_UM * 1000
    assert 0 <= r['xRange'][0] and r['xRange'][1] <= field
    assert 0 <= r['yRange'][0] and r['yRange'][1] <= field
    assert r['frameRange'] == [0, FRAMES - 1]
    # Real photon counts and a precision of nanometres, far below the 100 nm pixel.
    assert r['photonsMin'] > 0 and r['photonsMedian'] > 500
    assert 0 < r['precisionMedian'] < 30
    assert 50 < r['sigmaMedian'] < 300

    # The viewer shows the preview at the same scale, with the render panel live.
    shown = [layer for layer in r['layers'] if layer['type'] == 'Image' and layer['visible']]
    assert len(shown) == 1 and shown[0]['shape'] == made['shape']
    assert shown[0]['scale'] == pytest.approx([10.0, 10.0])
    status = r['renderPanel']['status']
    if 'napari-storm package' in status:
        # Without the optional napari-storm package nothing could draw a
        # change, so the panel is disabled and says why instead of counting
        # (the CI test extra does not carry it).
        assert not r['renderPanel']['enabled']
        assert 'not installed' in status
    else:
        assert r['renderPanel']['enabled']
        assert f"{made['count']:,}" in status


def test_the_localizations_are_the_blinking_tubulin(r):
    # Molecules bleach or switch off: far fewer events at the end than at the start
    # (measured 487 per frame in the first ten, 65 in the last ten).
    assert r['firstTen'] > 3 * r['lastTen']
    # They are where the tubulin is, with the right orientation: the density image
    # against the summed frames (both smoothed by 1.5 px) measured 0.49, and
    # 0.08 / 0.19 / 0.02 mirrored in X, in Y and transposed.
    assert r['agreement'] > 0.4
    # The radial aster of the rebuilt tubulin sample is more symmetric than the old cage: the worst
    # mirror now measures 0.31 against 0.51 (0.6 of the right orientation was 0.3).
    assert max(r['flippedX'], r['flippedY'], r['transposed']) < 0.75 * r['agreement']


def test_filtering_localizations_by_photons_keeps_the_bright_ones(r):
    assert len(r['filtered']) == 1
    assert r['filtered'][0]['kind'] == 'localization'
    # A 30th-percentile cut keeps about 70 %%, none below the cut.
    assert r['keptCount'] == pytest.approx(0.7 * r['made'][0]['count'], rel=0.05)
    assert r['keptMin'] >= r['cut']
