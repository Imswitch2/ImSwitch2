"""MoNaLISA timelapse that holds the reconstructed intensity against bleaching.

What it does
  Runs the scan the Scan widget holds once per timepoint, records it into
  memory, reconstructs it with the ImProcess MoNaLISA reconstructor (the
  unified Gaussian one, mode Fast unless RECON_PARAMS says otherwise) and
  shows the reconstruction as it comes in.

  The first SETTLE_TIMEPOINTS let the sample settle: they run at
  START_POWER_ACT and are recorded, shown and logged, but the correction
  never sees them. After them the script sets the power of the activation
  laser ACT_LASER every CORRECT_EVERY timepoints (every timepoint by
  default) so the reconstructed intensity stays at a fixed target:

      f(P_next) = f(P) * (1/B) ** AHEAD * (target / level) ** GAIN

  f is how the signal answers the 405 power (the response, below). B is the
  fraction of the signal that survives one timepoint and level the
  intensity now: both from a straight line through the logarithms of the
  last BLEACH_WINDOW intensities (never a settling one), each first
  converted to the current power through f. The line averages the noise of
  single timepoints out, and since the conversion goes through f, power
  changes inside the window do not read as bleaching. AHEAD =
  (CORRECT_EVERY + 1) / 2 timepoints from now is the middle of the next
  stretch at one power, so the first factor makes up in advance for the
  bleaching until then; the second pulls the level back to the target,
  GAIN of the gap per correction. The target is TARGET_FRACTION of the mean
  of the first REFERENCE_TIMEPOINTS after the settling, and it never moves:
  a drop that is not corrected at once is corrected later. The power stays
  between MIN_POWER_ACT and MAX_POWER_ACT, changes by at most a factor
  MAX_STEP_FACTOR per correction, and is never raised past the saturation
  limit (below).

  Correcting every timepoint keeps the level within about one timepoint's
  bleaching (and one timepoint's noise) of the target; blocks of
  CORRECT_EVERY timepoints at one power sag by CORRECT_EVERY timepoints'
  bleaching from start to end.

The response, and the saturation limit
  The signal goes as f(P) = 1 - exp(-(P / SATURATION_POWER) ** RESPONSE_EXPONENT):
  well below SATURATION_POWER the power law P ** RESPONSE_EXPONENT, around
  it the activation saturates (everything that can be switched on is), and
  more 405 adds less and less signal. With SATURATION_POWER = None it is
  the power law at every power. The calibration (below) measures both.
  The local exponent -- how many % more signal 1 % more power gives --
  falls with the power from RESPONSE_EXPONENT towards 0. Where it is below
  MIN_LOCAL_EXPONENT the script raises the 405 no further: the switching
  fatigue of a reversibly switchable protein grows with the 405 dose, so up
  there more 405 burns the sample faster than it brings signal back. When
  the target needs more than that, the script says so, holds that power
  and lets the level fall. Once the fit spans BLEACH_WINDOW timepoints the
  script prints how much more signal the 405 can still give and, at the
  bleaching it measures then, for at most how many timepoints that holds
  the target (fewer in practice: more 405 bleaches faster).

  The response only has to be about right. The window fit makes the steady
  compensation follow the bleaching whatever the exponent; the exponent
  sets how fast a gap to the target closes. Too large an exponent closes it
  slowly; one below GAIN times the true local exponent overshoots, and one
  below half of that oscillates -- so with GAIN = 0.5 an exponent up to
  about 4 times too small still settles.

The grid
  The first timepoint is reconstructed with Auto localization and Auto scan
  orientation; the grid and the orientation it found are then locked, and
  every later timepoint is reconstructed with them, so all intensities are
  measured on the same foci. To give the grid yourself, put
  'localization_mode': 'Manual' and the manual_offset_*_px /
  manual_period_*_px values into RECON_PARAMS; a grid or orientation you set
  there is never replaced.

Which power the scan uses
  A laser line in the scan ('405 (ON)') is a gate; the scan reads its power
  from the gate's power device, either from that device's Live setting or,
  with separate Live and Scan powers, from its Scan setting. Before anything
  is lit the script prints, for the three lasers, which device and which
  setting the scan reads, and it writes every power there -- then reads it
  back and stops if the scan would use another value. It refuses to run when
  the 405 power comes from the scan's analog output (change it in the Scan
  widget instead), when the 405 is not part of the scan, or when two lasers
  share one power device but are asked for different powers.

Calibration (do this first, on a spot next to the one you image)
  With CALIBRATION_POWERS listed, the script runs no timelapse. It scans at
  the first (lowest) power, then at every other power, each followed by the
  first power again: a reference before and after every measurement, so the
  bleaching of the calibration itself -- which grows with the 405 power --
  is divided out where it happened. It reconstructs every scan, fits the
  response and prints RESPONSE_EXPONENT and SATURATION_POWER to copy into
  the timelapse, the local exponent at each power, the limit
  MIN_LOCAL_EXPONENT puts on the power, and what each power costs in
  bleaching per scan. Start the timelapse (START_POWER_ACT) well below
  the limit: holding the level at a loss b per timepoint needs f to grow
  by 1/(1-b) every timepoint, and the room to grow is f(limit) / f(start).

Output
  The image view: the latest reconstruction ("MoNaLISA live"), and at the end
  the whole timelapse as a stack ("MoNaLISA timelapse").
  In the recording folder:
    <NAME>_log.csv             per timepoint: time, 405 power, intensity,
                               fitted level, bleaching per timepoint, next
                               power; written as the timelapse runs
    <NAME>_calibration.csv     instead, with CALIBRATION_POWERS
    <NAME>_raw/ (SAVE_RAW)     each scan's raw recording, HDF5
    <NAME>_timelapse.tif (SAVE_RECONSTRUCTIONS)   the reconstructed stack

Setup
  A MoNaLISA Scan widget whose TTL cycle triggers the camera and switches the
  three lasers, the camera, the Laser, Recording and Image widgets. Set up the
  scan in the Scan widget first -- the script runs whatever it shows. The
  script sets powers but never switches a laser on; at the end it switches
  all three off, sets the Live powers it wrote to 0 and puts back any Scan
  power it changed. Change CAMERA, the laser names and the powers to yours
  (in the units the Laser widget shows).
"""

import csv
import math
import os
import time

import numpy as np
import tifffile

from imswitch.improcess.model.DataObj import DataObj
from imswitch.improcess.reconstructors.run import run_reconstruction
from imswitch.improcess.workflows import bootstrap_registry

# --- Your microscope ---------------------------------------------------------
CAMERA = 'Green'
EXC_LASER = '488 (EXC)'
EXC_POWER = 100.0            # laser units; fixed
OFF_LASER = '488 (OFF)'
OFF_POWER = 100.0            # laser units; fixed
ACT_LASER = '405 (ON)'
START_POWER_ACT = 15.0       # laser units; well below the saturation limit (see Calibration)
MIN_POWER_ACT = 1.0          # laser units; never set lower than this
MAX_POWER_ACT = 100.0        # laser units; never set higher than this

# --- The timelapse -----------------------------------------------------------
NAME = 'omprs2_26t_monalisa_timelapse_bleach_corr_2'
TIMEPOINTS = 50
INTERVAL_S = 0.0             # from the start of one timepoint to the next;
                             # shorter than scan + reconstruction = back to back

# --- The response (from the calibration) -------------------------------------
RESPONSE_EXPONENT = 2.0      # I ~ P_act ** exponent well below saturation
SATURATION_POWER = None      # laser units; None = no saturation (a power law)
MIN_LOCAL_EXPONENT = 0.25    # never raise the 405 where 1 % more adds less than this % signal

# --- Compensation ------------------------------------------------------------
SETTLE_TIMEPOINTS = 5        # first timepoints, at START_POWER_ACT, left out of the correction
CORRECT_EVERY = 1            # the 405 power changes once per this many timepoints
TARGET_FRACTION = 0.95       # hold this fraction of the starting level
REFERENCE_TIMEPOINTS = 2     # the starting level = mean of this many timepoints after settling
GAIN = 0.5                   # share of the gap to the target closed per correction
BLEACH_WINDOW = 8            # timepoints the bleaching and the level are fitted on
MAX_STEP_FACTOR = 1.5        # the power changes by at most this factor per correction

# --- Calibration -------------------------------------------------------------
CALIBRATION_POWERS = []      # e.g. [2, 5, 10, 20, 40, 80]: calibrate instead of the timelapse

# --- Reconstruction ----------------------------------------------------------
# Any key of the MoNaLISA reconstructor's parameters (the ImProcess MoNaLISA
# panel); the rest keep their defaults.
RECON_PARAMS = {
    'preset': 'Fast',               # 'Fast', 'Full' or 'DLL-equivalent'
    'device': 'CPU',                # 'CPU' or 'GPU'
    'spot_width_mode': 'Manual/default',   # one fixed spot width for every timepoint
    'spot_fwhm': 220.0,
    'spot_fwhm_unit': 'nm',
    'background': 'constant',       # background fitted out: intensity = signal only
}
PIXEL_SIZE_NM = None         # camera pixel in the sample; None = the recording's
SAVE_RAW = True
SAVE_RECONSTRUCTIONS = True


# --- The response and the controller (no microscope in here) -----------------

class Response:
    """How the signal answers the 405 power: f(P) = 1 - exp(-(P / Ps) ** m).

    Ps = None is the power law P ** m. Only ratios of f matter, so log() is
    the logarithm of f up to a constant.
    """

    def __init__(self, exponent, saturation=None):
        if not exponent or exponent <= 0:
            raise ValueError('RESPONSE_EXPONENT must be positive')
        if saturation is not None and saturation <= 0:
            raise ValueError('SATURATION_POWER must be positive, or None')
        self.m = float(exponent)
        self.ps = None if saturation is None else float(saturation)

    def log(self, power):
        if self.ps is None:
            return self.m * math.log(power)
        x = (power / self.ps) ** self.m
        return math.log(-math.expm1(-x)) if x > 1e-12 else self.m * math.log(power / self.ps)

    def localExponent(self, power):
        """d log f / d log P: % more signal per % more power."""
        if self.ps is None:
            return self.m
        x = (power / self.ps) ** self.m
        return self.m * x / math.expm1(x) if x > 1e-12 else self.m

    def powerFor(self, logValue):
        """The power at which log() is logValue; inf where f cannot get there."""
        if self.ps is None:
            return math.exp(logValue / self.m)
        f = math.exp(logValue)
        if f >= 1.0:
            return math.inf
        return self.ps * (-math.log1p(-f)) ** (1.0 / self.m)

    def limit(self, minExponent):
        """The highest power whose local exponent is still minExponent; inf for none."""
        if self.ps is None or not minExponent or minExponent <= 0:
            return math.inf
        if self.m <= minExponent:
            return 0.0
        lo, hi = 1e-9, 1.0          # x = (P / Ps) ** m, where m x / (e^x - 1) falls from m to 0
        while self.m * hi / math.expm1(hi) > minExponent:
            hi *= 2.0
        for _ in range(100):
            mid = 0.5 * (lo + hi)
            if self.m * mid / math.expm1(mid) > minExponent:
                lo = mid
            else:
                hi = mid
        return self.ps * lo ** (1.0 / self.m)


class Decision:
    def __init__(self, phase, next_power=None, level=None, bleach=None, note=''):
        self.phase = phase
        self.next_power = next_power
        self.level = level
        self.bleach = bleach
        self.note = note


class Planner:
    """Decides the 405 power from the intensities so far; touches no hardware."""

    def __init__(self):
        if REFERENCE_TIMEPOINTS < 1 or CORRECT_EVERY < 1 or SETTLE_TIMEPOINTS < 0:
            raise ValueError('REFERENCE_TIMEPOINTS and CORRECT_EVERY must be at least 1, '
                             'SETTLE_TIMEPOINTS at least 0')
        if BLEACH_WINDOW < 3:
            raise ValueError('BLEACH_WINDOW must be at least 3 timepoints')
        if START_POWER_ACT <= 0 or MIN_POWER_ACT <= 0:
            raise ValueError('START_POWER_ACT and MIN_POWER_ACT must be positive')
        self.response = Response(RESPONSE_EXPONENT, SATURATION_POWER)
        self.limit = self.response.limit(MIN_LOCAL_EXPONENT)
        if self.limit <= 0:
            raise ValueError(f'RESPONSE_EXPONENT {RESPONSE_EXPONENT} is below '
                             f'MIN_LOCAL_EXPONENT {MIN_LOCAL_EXPONENT}: no power is worth raising to')
        self.ceiling = min(MAX_POWER_ACT, self.limit)
        self.intensities, self.powers = [], []
        self.target = None
        self.lostAt = None       # first timepoint the power was held at the ceiling
        self.bleachRate = None   # -log of the fraction surviving a timepoint, last fit
        self.fitPoints = 0       # timepoints that fit was made on

    def start(self):
        return min(max(START_POWER_ACT, MIN_POWER_ACT), MAX_POWER_ACT)

    def record(self, t, power, intensity):
        """Takes timepoint t (its power and intensity); returns the Decision for the next."""
        self.intensities.append(float(intensity))
        self.powers.append(float(power))
        measured = t + 1 - SETTLE_TIMEPOINTS      # timepoints since the settling, this one included
        if self.target is None and measured >= REFERENCE_TIMEPOINTS:
            reference = self.intensities[SETTLE_TIMEPOINTS:SETTLE_TIMEPOINTS + REFERENCE_TIMEPOINTS]
            self.target = TARGET_FRACTION * float(np.mean(reference))
        if measured <= 0:
            return Decision('settle')
        if self.target is None:
            return Decision('reference')
        if measured % CORRECT_EVERY != 0 or t >= TIMEPOINTS - 1:
            return Decision('measure')
        return self.correct()

    def correct(self):
        power = self.powers[-1]
        k = min(BLEACH_WINDOW, len(self.intensities) - SETTLE_TIMEPOINTS)
        if k < 3:
            return Decision('correct', note='fitting needs 3 timepoints')
        window = np.asarray(self.intensities[-k:], dtype=float)
        if np.any(window <= 0):
            return Decision('correct', note='intensity not positive: power held')
        f = self.response
        atPower = np.log(window) - np.array([f.log(p) - f.log(power) for p in self.powers[-k:]])
        slope, intercept = np.polyfit(np.arange(k), atPower, 1)
        level = math.exp(intercept + slope * (k - 1))
        bleach = max(-slope, 0.0)       # a rising fit is noise, not negative bleaching
        self.bleachRate, self.fitPoints = bleach, k
        ahead = (CORRECT_EVERY + 1) / 2.0
        wantedLog = f.log(power) + bleach * ahead + GAIN * math.log(self.target / level)
        wanted = f.powerFor(wantedLog)
        new = min(max(wanted, power / MAX_STEP_FACTOR), power * MAX_STEP_FACTOR)
        new = max(new, MIN_POWER_ACT)
        ceiling = max(self.ceiling, min(power, MAX_POWER_ACT))   # never pushed down by the limit
        note = ''
        if new >= ceiling and wanted > ceiling:
            new = ceiling
            if ceiling < MAX_POWER_ACT:
                note = (f'at the saturation limit {ceiling:.3g} (wanted '
                        f'{"more than f can give" if math.isinf(wanted) else f"{wanted:.3g}"})')
            else:
                note = f'at MAX_POWER_ACT (wanted {wanted:.3g})'
            if self.lostAt is None:
                self.lostAt = len(self.intensities) - 1
        elif new <= MIN_POWER_ACT and wanted < MIN_POWER_ACT:
            note = f'at MIN_POWER_ACT (wanted {wanted:.3g})'
        elif new != wanted:
            note = f'step limited (wanted {wanted:.3g})'
        return Decision('correct', next_power=new, level=level, bleach=1.0 - math.exp(-bleach),
                        note=note)


    def outlook(self):
        """(how much more signal the 405 can still give, about how many timepoints
        that holds the target at the last fitted bleaching); None before a fit
        on a full BLEACH_WINDOW."""
        if self.bleachRate is None or self.fitPoints < BLEACH_WINDOW:
            return None
        power = self.powers[-1]
        room = math.exp(self.response.log(max(self.ceiling, power)) - self.response.log(power))
        timepoints = math.log(room) / self.bleachRate if self.bleachRate > 0 else math.inf
        return room, timepoints


def fitResponse(powers, values):
    """(exponent, saturation power or None, rms residual of log f) through (power, value)."""
    p = np.asarray(powers, dtype=float)
    y = np.log(np.asarray(values, dtype=float))
    best = None
    for m in np.arange(0.2, 4.0001, 0.01):
        for ps in np.geomspace(p.min() / 10.0, p.max() * 100.0, 300):
            x = (p / ps) ** m
            logf = np.where(x > 1e-12, np.log(-np.expm1(-np.maximum(x, 1e-300))),
                            m * np.log(p / ps))
            r = y - logf
            r = r - r.mean()
            sse = float(np.sum(r ** 2))
            if best is None or sse < best[0]:
                best = (sse, m, ps)
    sse, m, ps = best
    if ps >= 20.0 * p.max():
        # No sign of saturation over these powers: the power law fits as well.
        m, _ = np.polyfit(np.log(p), y, 1)
        ps = None
        r = y - m * np.log(p)
        sse = float(np.sum((r - r.mean()) ** 2))
    return float(m), (None if ps is None else float(ps)), math.sqrt(sse / len(p))


# --- Laser powers ------------------------------------------------------------

def scanState(laser):
    return api.imcontrol.getLaserAcquisitionState(laser)


def settable(state):
    """Whether the script can set the power the scan uses for this laser."""
    return (state['active_for_scan'] and state['power_control'] == 'direct'
            and state['value_context'] is not None)


def describe(laser, state):
    if not state['active_for_scan']:
        return f'{laser}: not part of the scan'
    if state['power_control'] != 'direct':
        return (f'{laser}: power device {state["power_device"]}, power from the '
                f'scan\'s analog output')
    return (f'{laser}: power device {state["power_device"]}, {state["power_mode"]} '
            f'mode, the scan reads its {state["value_context"]} setting '
            f'(now {state["value"]} {state.get("value_units") or ""})')


def checkLasers():
    """Print which power the scan uses for each laser; stop if the 405 cannot be driven."""
    requested = {ACT_LASER: START_POWER_ACT, EXC_LASER: EXC_POWER, OFF_LASER: OFF_POWER}
    states = {laser: scanState(laser) for laser in requested}
    for laser, state in states.items():
        print(describe(laser, state))
    act = states[ACT_LASER]
    if not act['active_for_scan']:
        raise RuntimeError(f'{ACT_LASER} is not part of the scan: nothing to compensate with')
    if not settable(act):
        raise RuntimeError(f'the scan drives the power of {ACT_LASER} through its analog '
                           f'output; the script cannot change it between timepoints')
    byDevice = {}
    for laser, state in states.items():
        if settable(state):
            byDevice.setdefault(state['power_device'], []).append(laser)
    for device, lasers in byDevice.items():
        if len(lasers) > 1 and len({requested[laser] for laser in lasers}) > 1:
            raise RuntimeError(f'{", ".join(lasers)} share the power device {device}: '
                               f'one power for all of them, but different powers are set')
    for laser in (EXC_LASER, OFF_LASER):
        if not settable(states[laser]):
            log.warning(f'{laser}: its power is not set by the script')
    return states


def setScanPower(laser, value):
    """Set the power the next scan uses for `laser`; returns it as the scan will read it.

    The value is rounded to the decimals the Laser widget shows: after every
    scan the laser is set back to the widget's displayed value, so an
    unrounded power would only hold for the first scan after it was set.
    """
    state = scanState(laser)
    if not settable(state):
        raise RuntimeError(describe(laser, state) + ': its power cannot be set')
    decimals = state.get('value_decimals')
    if decimals is not None:
        smallest = 10.0 ** -int(decimals)
        value = max(round(float(value), int(decimals)), smallest if value > 0 else 0.0)
    device, setting = state['power_device'], state['value_context']
    written.setdefault(device, (setting, state['value']))
    api.imcontrol.setLaserPowerSetting(device, value, setting)
    applied = scanState(laser)['value']
    if applied is None or not math.isclose(float(applied), float(value),
                                           rel_tol=1e-3, abs_tol=1e-6):
        raise RuntimeError(f'set {laser} ({device}, {setting}) to {value}, '
                           f'but the scan would use {applied}')
    return float(applied)


def switchOff():
    """Lasers off, Live powers written to 0, Scan powers put back. Each on its own."""
    for laser in (ACT_LASER, EXC_LASER, OFF_LASER):
        try:
            api.imcontrol.setLaserActive(laser, False)
        except Exception as error:
            log.error(f'could not switch {laser} off: {error}')
    for device, (setting, before) in written.items():
        try:
            if setting == 'scan':
                api.imcontrol.setLaserPowerSetting(device, before, 'scan')
            else:
                api.imcontrol.setLaserPowerSetting(device, 0, 'live')
                api.imcontrol.setLaserActive(device, False)
        except Exception as error:
            log.error(f'could not reset {device}: {error}')


# --- Recording and reconstruction --------------------------------------------

def recordScan():
    """One scan into memory; returns the camera's part of the result."""
    result = api.imcontrol.recordScanToMemory(CAMERA, timeout=600, structured=True)
    camera = result.detector(CAMERA)
    if not camera.complete:
        log.warning(f'{camera.framesRecorded} of {camera.framesExpected} frames '
                    f'({camera.outcome}): reconstructing what arrived')
    if SAVE_RAW:
        result.save(os.path.join(recFolder, f'{NAME}_raw'))
    return camera


def pixelSizeNm(camera):
    """The camera pixel in the sample: PIXEL_SIZE_NM, else what the recording says."""
    if PIXEL_SIZE_NM:
        return float(PIXEL_SIZE_NM)
    if camera.pixelSizeUm and float(camera.pixelSizeUm[-1]) > 0:
        return 1000.0 * float(camera.pixelSizeUm[-1])
    raise RuntimeError(f'the recording of {CAMERA} gives no pixel size: set PIXEL_SIZE_NM')


def lockCalibration(result):
    """Lock the grid and the scan orientation the first reconstruction found.

    Only what was Auto is locked: a Manual grid or orientation in
    RECON_PARAMS stays as it is.
    """
    snapshot = result.params['calibration_snapshot']
    grid = snapshot['resolved_localization']
    if snapshot['localization_source'] == 'Auto' and grid:
        locked.update(localization_mode='Locked', locked_localization=grid,
                      locked_localization_id=f'{NAME}_t0',
                      locked_localization_name=f'{NAME}, first timepoint')
    orientation = snapshot['resolved_orientation']
    if snapshot['orientation_source'] == 'Auto' and orientation:
        locked.update(orientation_mode='Manual', orientation=orientation)
    lattice = (grid or {}).get('lattice', {})
    rounded = {key: [round(float(v), 2) for v in lattice.get(key, ())]
               for key in ('a1', 'a2', 'offset')}
    print(f'grid locked (px): a1 {rounded["a1"]}, a2 {rounded["a2"]}, '
          f'offset {rounded["offset"]}; scan orientation {orientation or "as recorded"}')


def reconstruct(camera, name):
    """Reconstruct one scan from memory; returns the reconstructed image (Y, X)."""
    with camera.openRecording() as recording:
        dataObj = DataObj(name, CAMERA, file=recording)
        params = {**type(reconstructor).default_params(), **RECON_PARAMS,
                  'pixel_size_nm': pixelSizeNm(camera), **locked}
        params = reconstructor.prepare_params(dataObj, params)
        result = run_reconstruction(reconstructor, dataObj, params).result
    if not locked:
        lockCalibration(result)
    # result.data is the reconstruction; leading T/C/Z axes of length 1 dropped.
    # Pixels no focus measured are 0 -- the same pixels at every timepoint,
    # since the grid is locked, so they scale every mean alike.
    return np.squeeze(np.asarray(result.data, dtype=np.float32))


def measure(name):
    """Scan, reconstruct, show; returns the mean of the reconstruction."""
    image = reconstruct(recordScan(), name)
    images.append(image)
    show(image, 'MoNaLISA live')
    return float(np.mean(image))


class CsvLog:
    """A CSV in the recording folder, written and flushed row by row."""

    def __init__(self, path):
        self.path, self.file, self.writer = path, None, None

    def write(self, row):
        if self.writer is None:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self.file = open(self.path, 'w', newline='', encoding='utf-8')
            self.writer = csv.DictWriter(self.file, fieldnames=list(row))
            self.writer.writeheader()
        self.writer.writerow(row)
        self.file.flush()

    def close(self):
        if self.file is not None:
            self.file.close()
            print('log:', self.path)


# --- Timelapse and calibration -----------------------------------------------

def waitForSlot(t, t0, late):
    """Sleep until timepoint t's slot; True once a timepoint started late."""
    lag = time.monotonic() - (t0 + t * INTERVAL_S)
    if lag < 0:
        sleep(-lag)
    elif t > 0 and lag > 1 and not late:
        log.warning(f'timepoint {t} starts {lag:.1f} s late: scan + reconstruction take '
                    f'longer than INTERVAL_S, the timepoints run back to back')
        return True
    return late


def runTimelapse(csvLog):
    planner = Planner()
    response = planner.response
    if SETTLE_TIMEPOINTS + REFERENCE_TIMEPOINTS + 2 >= TIMEPOINTS:
        log.warning('TIMEPOINTS ends before the first correction: the 405 power never changes')
    print(f'response: local exponent {response.localExponent(planner.start()):.2f} at the '
          f'start power {planner.start():.3g}; the 405 is raised no further than '
          f'{planner.ceiling:.3g}' + (' (the saturation limit)'
                                      if planner.ceiling < MAX_POWER_ACT else ''))
    if planner.start() >= planner.ceiling:
        log.warning(f'START_POWER_ACT {START_POWER_ACT} is at or above the saturation limit '
                    f'{planner.limit:.3g}: there is no room to compensate the bleaching')
    power = setScanPower(ACT_LASER, planner.start())
    late, announced, foreseen = False, False, False
    t0 = time.monotonic()
    for t in range(TIMEPOINTS):
        late = waitForSlot(t, t0, late)
        tStart = time.monotonic() - t0
        intensity = measure(f'{NAME}_t{t:03d}')
        decision = planner.record(t, power, intensity)
        if planner.target is not None and not announced:
            print(f'target intensity {planner.target:.4g}')
            announced = True
        row = {'timepoint': t, 'time_s': round(tStart, 2), 'phase': decision.phase,
               'act_power': power, 'intensity': intensity,
               'of_target': '' if planner.target is None else intensity / planner.target,
               'level': '', 'bleach_per_timepoint': '', 'next_act_power': '', 'note': ''}
        text = f't={t:3d}  {tStart:7.1f} s  405 {power:.3g}  intensity {intensity:.4g}'
        if planner.target is not None:
            text += f' ({intensity / planner.target:6.1%})'
        if decision.phase == 'settle':
            text += '  (settling)'
        if decision.next_power is not None and decision.next_power != power:
            power = setScanPower(ACT_LASER, decision.next_power)
        if decision.phase == 'correct':
            row.update(next_act_power=power, note=decision.note)
            if decision.level is not None:
                row.update(level=decision.level, bleach_per_timepoint=decision.bleach)
                text += (f'  level {decision.level / planner.target:6.1%}  '
                         f'bleach {decision.bleach:5.1%}/tp  -> 405 {power:.3g}')
            if decision.note:
                text += f'  ({decision.note})'
        print(text)
        csvLog.write(row)
        if not foreseen and planner.outlook() is not None:
            room, timepoints = planner.outlook()
            print(f'outlook: the 405 can raise the signal {room:.2f}x more (up to '
                  f'{planner.ceiling:.3g}); at {1 - math.exp(-planner.bleachRate):.1%} bleaching '
                  f'per timepoint that holds the target for at most about {timepoints:.0f} more '
                  f'timepoints (fewer, as more 405 bleaches faster)')
            foreseen = True
    summarize(planner)


def summarize(planner):
    """How well the target was held after the reference timepoints."""
    start = SETTLE_TIMEPOINTS + REFERENCE_TIMEPOINTS
    if planner.target is None or len(planner.intensities) <= start:
        return
    rel = np.asarray(planner.intensities[start:]) / planner.target - 1.0
    print(f'after the reference: {np.mean(np.abs(rel) <= 0.05):.0%} of the timepoints within '
          f'5 % of the target, rms deviation {np.sqrt(np.mean(rel ** 2)):.1%}; 405 power '
          f'{planner.powers[0]:.3g} -> {planner.powers[-1]:.3g}')
    if planner.lostAt is not None:
        log.warning(f'from timepoint {planner.lostAt} the target needed more 405 than '
                    f'{planner.ceiling:.3g}: the level was let fall from there '
                    f'(last timepoint {rel[-1] + 1:.0%} of the target)')


def runCalibration(csvLog):
    powers = sorted(float(p) for p in CALIBRATION_POWERS)
    if len(powers) < 3 or powers[0] <= 0:
        raise ValueError('CALIBRATION_POWERS needs at least 3 positive powers')
    reference = setScanPower(ACT_LASER, powers[0])
    refs = [measure(f'{NAME}_cal_ref00')]
    print(f'reference 405 {reference:.3g}: intensity {refs[0]:.4g}')
    measured = []
    for i, power in enumerate(powers[1:], start=1):
        applied = setScanPower(ACT_LASER, power)
        value = measure(f'{NAME}_cal{i:02d}')
        setScanPower(ACT_LASER, reference)
        refs.append(measure(f'{NAME}_cal_ref{i:02d}'))
        measured.append((applied, value))
        print(f'405 {applied:.3g}: intensity {value:.4g}  reference after it {refs[-1]:.4g}')
    if min(refs) <= 0 or any(v <= 0 for _, v in measured):
        raise RuntimeError('an intensity is not positive: no response to fit')
    # Each power against the reference scans just before and after it.
    points = [(reference, 1.0)]
    for i, (power, value) in enumerate(measured):
        points.append((power, value / math.sqrt(refs[i] * refs[i + 1])))
    exponent, saturation, rms = fitResponse(*zip(*points))
    response = Response(exponent, saturation)
    limit = response.limit(MIN_LOCAL_EXPONENT)
    print('   405   relative signal   local exponent (fit)   loss per scan pair')
    for i, (power, relative) in enumerate(points):
        loss = '' if i == 0 else f'{1 - refs[i] / refs[i - 1]:6.1%}'
        print(f'  {power:6.3g}   {relative:8.3f}          {response.localExponent(power):5.2f}'
              f'              {loss}')
        csvLog.write({'act_power': power, 'relative_signal': relative,
                      'local_exponent_fit': response.localExponent(power),
                      'loss_per_scan_pair': '' if i == 0 else 1 - refs[i] / refs[i - 1]})
    print(f'fit: rms {rms:.1%} in log intensity. For the timelapse:')
    print(f'RESPONSE_EXPONENT = {exponent:.2f}')
    print(f'SATURATION_POWER = {"None" if saturation is None else f"{saturation:.3g}"}')
    if math.isinf(limit):
        print(f'no saturation over these powers: the 405 is limited only by MAX_POWER_ACT')
    else:
        print(f'saturation limit (local exponent {MIN_LOCAL_EXPONENT}): 405 {limit:.3g}; '
              f'start the timelapse well below it')


# --- Run (the Script Runner runs this file top to bottom) ---------------------

log = getLogger()
recFolder = api.imcontrol.getRecFolder()
reconstructor = bootstrap_registry().get_reconstructor('monalisa')
written = {}                 # power device -> (setting, value before the script)
locked = {}                  # grid + orientation of the first timepoint, once found
images = []
csvLog = CsvLog(os.path.join(recFolder, f'{NAME}_{"calibration" if CALIBRATION_POWERS else "log"}.csv'))
states = checkLasers()           # nothing is lit or written before this passes
try:
    for laser, power in ((EXC_LASER, EXC_POWER), (OFF_LASER, OFF_POWER)):
        if settable(states[laser]):
            setScanPower(laser, power)
    if CALIBRATION_POWERS:
        runCalibration(csvLog)
    else:
        runTimelapse(csvLog)
finally:
    # Lasers first: whatever went wrong, the sample should not stay lit.
    switchOff()
    try:
        csvLog.close()
    except Exception as error:
        log.error(f'could not close the log: {error}')
    if images and len({image.shape for image in images}) == 1:
        stack = np.stack(images)
        show(stack, 'MoNaLISA timelapse')
        if SAVE_RECONSTRUCTIONS:
            try:
                path = os.path.join(recFolder, f'{NAME}_{"calibration" if CALIBRATION_POWERS else "timelapse"}.tif')
                os.makedirs(recFolder, exist_ok=True)
                tifffile.imwrite(path, stack.astype(np.float32), imagej=True,
                                 metadata={'axes': 'TYX'})
                print('reconstructions:', path)
            except Exception as error:
                log.error(f'could not save the reconstructions: {error}')
