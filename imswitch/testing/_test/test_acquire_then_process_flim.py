"""FLIM demo: record one lifetime scan on the simulated Time Tagger, open it in
ImProcess -- one run of the real program.

The virtual sample (``timeTagger.mockSample`` = ``beads_two_lifetimes``) declares
what is where: beads of 1.5 ns and of 4.0 ns on a dim 3.0 ns background, and the
APD beside the card images the same beads. The scan writes the *lifetime map* of
the FLIM detector (one frame per scan, float32, ns) and the APD intensity.

The setup's ``processing`` block offers only MoNaLISA and View only -- ImProcess has
no lifetime reconstructor or processor (the lifetime is fitted in ImControl, by the
detector's ``fit_method``, here ``moment``) -- so ImProcess shows the map as an
image, which is what is asserted: shape, axes, scale and the pixels equal to the file.

The reference for the fitted values is the mock's own physics, not the declared
lifetimes: the mean-arrival-time ("moment") estimate of a decay folded on the
80 MHz laser period reads low by the window's truncation and the IRF width
(docs/timetagger/validation.rst, step 10), 1.21 ns for a 1.5 ns bead and 2.97 ns
for a 4.0 ns bead with the mock's IRF (350 ps FWHM at 1.0 ns) and 32 ps bins; the
recording has to read what the model predicts, and keep the two populations apart.
"""
import pytest

from ._acquire_then_process import needsRealViewer, story

pytestmark = [pytest.mark.nohardware, needsRealViewer]

SCRIPT = '''
import h5py
import numpy as np
from imswitch.imcontrol.model.interfaces.timetagger_mock import SAMPLE_PRESETS, decay_shape
from imswitch.testing.improcess import ImProcess
from imswitch.testing._test._acquire_then_process import correlation, newestRecording

FLIM, APD = 'FLIM', 'APD'

# -- acquire: one scan, both detectors ------------------------------------------
signals = api.imcontrol.signals()
scan = api.imcontrol.getScanParameters()
analog = scan['analogParameterDict']
api.imcontrol.setRecFileFormat('HDF5')
api.imcontrol.setRecModeScanOnce()
api.imcontrol.setRecFilename('flim')
api.imcontrol.setDetectorToRecord([FLIM, APD])
callAndWaitForSignal(signals.recordingEnded, api.imcontrol.startRecording, timeout=200)
flimPath = newestRecording(api, 'flim', FLIM)
apdPath = newestRecording(api, 'flim', APD)
with h5py.File(flimPath, 'r') as file:
    lifetime = file[FLIM + '/data'][...]
with h5py.File(apdPath, 'r') as file:
    intensity = file[APD + '/data'][...].astype(float)

# -- the sample as declared, and the moment estimate the model predicts ----------
ny, nx = lifetime.shape[-2:]
sample = SAMPLE_PRESETS['beads_two_lifetimes']()
truth, rate = sample.lifetime_map(ny, nx), sample.rate_map(ny, nx)
t = (np.arange(391) + 0.5) * 0.032                      # ns, the card's 32 ps bins
peak = int(np.argmax(decay_shape(t, np.array([1.5, 3.0, 4.0]), 1.0, 0.35, 12.5).sum(0)))


def predicted(tau):
    shape = decay_shape(t, tau, 1.0, 0.35, 12.5)
    return float((shape * t).sum() / shape.sum() - t[peak])


frame = lifetime[0]
inBead = {tau: (truth == tau) for tau in (1.5, 4.0)}
background = truth == 3.0
fitted = {tau: frame[mask] for tau, mask in inBead.items()}

# -- process: ImProcess shows the map ---------------------------------------------
mainWindow.setCurrentModule('improcess')
ip = ImProcess(rig)
offered = ip.reconstructors()
ip.selectReconstructor('view-only')
current = ip.open(flimPath)
shown = ip.result()
pixels = ip.data()
layers = ip.viewerLayers()
rig.screenshot('flim')

rig.report(
    offered=offered, scanLength=analog['axis_length'][:2], scanStep=analog['axis_step_size'][:2],
    frames=list(lifetime.shape), dtype=str(lifetime.dtype), apdFrames=list(intensity.shape),
    current=current, shown=shown, layers=layers,
    sameAsFile=bool(np.array_equal(pixels.reshape(lifetime.shape), lifetime)),
    beadPixels={str(tau): int(mask.sum()) for tau, mask in inBead.items()},
    median={str(tau): float(np.median(v)) for tau, v in fitted.items()},
    spread={str(tau): [float(x) for x in np.percentile(v, [10, 90])] for tau, v in fitted.items()},
    predicted={'1.5': predicted(1.5), '4.0': predicted(4.0)},
    backgroundPixels=int(background.sum()), backgroundMedian=float(np.median(frame[background])),
    backgroundFitted=float((frame[background] > 0).mean()),
    finite=bool(np.isfinite(lifetime).all()), lowest=float(lifetime.min()), highest=float(lifetime.max()),
    apdVsRate=correlation(intensity[0], rate),
    fittedAreBeads=float(((frame > 0) & (truth != 3.0)).sum() / max((frame > 0).sum(), 1)),
    beadsAreFitted=float(((frame > 0) & (truth != 3.0)).sum() / (truth != 3.0).sum()),
    apdInBeads=float(intensity[0][truth != 3.0].mean() / intensity[0][truth == 3.0].mean()),
)
'''


@pytest.fixture(scope='module')
def r(tmp_path_factory):
    """One run of the program serves every test of this story."""
    return story(SCRIPT, tmp_path_factory.mktemp('flim'), demo='flim')


def test_a_recorded_lifetime_scan_opens_in_improcess_as_the_map_it_is(r):
    # The setup's processing block offers no lifetime tool: only the two imaging ones.
    assert r['offered'] == ['monalisa', 'view-only']
    # One 50 x 50 pixel scan, one frame per detector.
    assert r['frames'] == [1, 50, 50] and r['apdFrames'] == [1, 50, 50]
    assert r['dtype'] == 'float32' and r['finite']
    current = r['current']
    assert current['dataset'] == 'FLIM' and current['shape'] == [1, 50, 50]
    assert current['axes'] == ['T', 'Y', 'X']
    # The pixel size is the scan's step, in um.
    assert r['scanStep'] == pytest.approx([0.1, 0.1])
    assert current['scales'][1:] == pytest.approx(r['scanStep']) and current['unit'] == 'um'
    shown = r['shown']
    assert shown['type'] == 'ViewOnlyResult' and shown['shape'] == [1, 50, 50]
    assert shown['axes'] == ['T', 'Y', 'X'] and shown['dtype'] == 'float32'
    assert shown['scales'][1:] == pytest.approx(r['scanStep'])
    assert r['sameAsFile']
    visible = [layer for layer in r['layers'] if layer['visible']]
    assert len(visible) == 1 and visible[0]['shape'] == [1, 50, 50]


def test_the_fitted_lifetimes_are_in_nanoseconds_and_where_the_virtual_beads_are(r):
    # 12 beads of each population are 195 and 189 px of the map.
    assert r['beadPixels'] == {'1.5': 195, '4.0': 189}
    # Nanoseconds, inside one laser period (12.5 ns), never negative.
    assert 0.0 <= r['lowest'] and r['highest'] < 12.5
    # Each population reads what the mock's physics gives for the moment estimator:
    # measured 1.216 and 2.905 ns against 1.198 and 2.967 ns predicted.
    assert r['median']['1.5'] == pytest.approx(r['predicted']['1.5'], abs=0.15)
    assert r['median']['4.0'] == pytest.approx(r['predicted']['4.0'], abs=0.15)
    # The moment reads low (truncation + IRF), not high, and the order of the beads is kept.
    assert r['median']['1.5'] < 1.5 and r['median']['4.0'] < 4.0
    assert r['median']['4.0'] > 2 * r['median']['1.5']
    assert r['spread']['1.5'][1] < r['spread']['4.0'][0] + 0.5
    # Photon-starved pixels (the dim background, below min_counts_per_pixel) are not fitted:
    # they read exactly 0 rather than a made-up lifetime.
    assert r['backgroundFitted'] < 0.05 and r['backgroundMedian'] == 0.0


def test_the_apd_beside_the_card_sees_the_same_beads(r):
    # The APD image is the card's photon-rate map (correlation 0.99 measured); the beads are
    # many times brighter than the background on it, and are the pixels that got fitted.
    assert r['apdVsRate'] > 0.9
    assert r['apdInBeads'] > 5
    # (measured 0.88 and 0.96: the bead blobs' skirts, below the declared 30 % of the
    # peak, are bright enough to be fitted too.)
    assert r['fittedAreBeads'] > 0.8 and r['beadsAreFitted'] > 0.9
