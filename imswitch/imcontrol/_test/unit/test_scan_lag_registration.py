"""The phase delay is the galvo's response lag as a TIME, and it registers
scans of different speeds.

A galvo that trails its command by a fixed time ``tau`` displaces the image
along the fast axis by ``v * tau``, with ``v = step / dwell`` the beam speed:
2 µm for a 40 µm overview at 0.2 µm and 10 µs with a 100 µs lag, 0.04 µm for
a region scanned at 0.02 µm and 50 µs. Uncompensated, a region picked on the
overview is scanned 1.96 µm off along the fast axis. The detectors read
``phase_delay`` (µs) later, converted to samples of their own clock per
scan, so with ``phase_delay == tau`` both scans land on the commanded
coordinates.

The galvo here is the designer's own waveform played ``tau`` late, read the
way the point detectors plan their line reads.
"""
import numpy as np
import pytest

from imswitch.imcontrol.model.scan_parameters import lag_samples_for
from imswitch.imcontrol.model.signaldesigners.GalvoScanDesigner import GalvoScanDesigner

from .test_galvo_signal_goldens import _params, _setup_sted_like

TAU_US = 100.0
OVERVIEW = dict(length=40.0, step=0.2, dwell_s=10e-6)
REGION = dict(length=4.0, step=0.02, dwell_s=50e-6)


def _fast_axis_error_um(scan, phase_delay_us, tau_us, line=3):
    """Where the beam is while each pixel of one line is read, less the
    pixel's commanded position, averaged over the line (µm): what a galvo
    ``tau_us`` behind its command shows when the detector reads
    ``phase_delay_us`` late. The lag-free scan is the reference."""
    setup = _setup_sted_like()
    rate = setup.scan.sampleRate
    conversion = setup.positioners['GalvoX'].managerProperties['conversionFactor']

    def beam_per_pixel(phase_us, lag_us):
        params = _params(['GalvoX', 'GalvoY'], [scan['length']] * 2, [scan['step']] * 2)
        params['sequence_time'] = scan['dwell_s']
        params['phase_delay'] = phase_us
        signals, _, info = GalvoScanDesigner().make_signal(params, setup)
        command = np.asarray(signals['GalvoX'], dtype=float) * conversion
        late = int(round(lag_us * 1e-6 * rate))
        beam = np.concatenate([np.full(late, command[0]), command[:len(command) - late]])
        # The detector's read plan (APD/PMT ScanWorker, raster_samples_consumed).
        pads = [int(p) for p in info['scan_pads_initpos']]
        higher = max(0, max(pads[1:]) - pads[0]) if len(pads) > 1 else 0
        start = (lag_samples_for(phase_us, rate) + info['scan_throw_startzero'] + higher
                 + pads[0] + info['scan_throw_settling'] + info['scan_throw_startacc']
                 + line * info['scan_samples_d2_period'])
        pixels, samples = info['n_pixels_fast'], info['samples_per_pixel']
        return beam[start:start + pixels * samples].reshape(pixels, samples).mean(axis=1)

    return float(np.mean(beam_per_pixel(phase_delay_us, tau_us) - beam_per_pixel(0, 0)))


def _speed_um_per_s(scan):
    return scan['step'] / scan['dwell_s']


def test_an_uncompensated_lag_displaces_each_scan_by_its_own_speed_times_the_lag():
    overview = _fast_axis_error_um(OVERVIEW, phase_delay_us=0, tau_us=TAU_US)
    region = _fast_axis_error_um(REGION, phase_delay_us=0, tau_us=TAU_US)
    assert overview == pytest.approx(-_speed_um_per_s(OVERVIEW) * TAU_US * 1e-6, abs=0.01)
    assert region == pytest.approx(-_speed_um_per_s(REGION) * TAU_US * 1e-6, abs=0.005)
    assert overview == pytest.approx(-2.0, abs=0.01)
    # what a region drawn on the overview is off by
    assert overview - region == pytest.approx(-1.96, abs=0.01)


def test_the_phase_delay_as_a_time_registers_both_speeds():
    for scan in (OVERVIEW, REGION):
        assert _fast_axis_error_um(scan, phase_delay_us=TAU_US, tau_us=TAU_US) \
            == pytest.approx(0.0, abs=1e-9)


def test_a_phase_delay_short_of_the_lag_leaves_speed_times_the_rest():
    left = _fast_axis_error_um(OVERVIEW, phase_delay_us=60, tau_us=TAU_US)
    assert left == pytest.approx(-_speed_um_per_s(OVERVIEW) * 40e-6, abs=0.01)
