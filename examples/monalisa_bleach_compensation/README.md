# MoNaLISA timelapse with bleaching compensation

`monalisa_bleach_compensated_timelapse.py` is a Script Runner script. It runs a
MoNaLISA timelapse and sets the 405 (ON) power between timepoints to hold
the reconstructed intensity against bleaching. It is never worse than the
naive timelapse at a constant `START_POWER_ACT`, whatever the length. The
docstring at the top of the script explains the control law and every
setting.

## The current version

- **Never worse than a constant 405 (the payback limit).** More 405 gives
  more signal at once, but it bleaches faster, and that loss stays for every
  later timepoint. The 405 goes above `START_POWER_ACT` only as far as it
  pays back by the last timepoint, for a sample no better than
  `WORST_RESPONSE_EXPONENT` (0.15) and `WORST_BLEACH_PER_POWER` (0.0016 per
  mW per timepoint). Those are the pessimistic ends of what the HeLa runs
  showed. Where the limit stops the 405, the target comes down to the
  measured level, so the signal never climbs back up. `TIMEPOINTS` must be
  the real length of the run.
- **The response is a power law**, `I ~ P ** RESPONSE_EXPONENT`, with a
  default of 0.4. On HeLa OMP25-rsEGFP2 (see below) the exponent was about
  0.15–0.25 between 10 and 50 mW and was not measured below 10 mW. In
  `simulate.py`, 0.4 held the target best across true exponents from 0.2 to
  1. The exponent only sets how fast a gap to the target closes. The steady
  compensation follows the measured bleaching whatever its value.
- **`MAX_POWER_ACT` caps the 405** at 30 by default, with `START_POWER_ACT`
  at 5. The 405 never goes below the start.
- **Fractional 405 powers.** With separate Live and Scan powers the 405 is
  set to `POWER_DECIMALS` (2) decimals, whatever the Laser widget shows. The
  scan uses the Scan setting as written; the Cobolt 06-01 driver sends it in
  mW with 4 decimals. With one power for Live and Scan, the widget's decimals
  still apply, because after every scan ImSwitch sets the laser back to the
  widget's displayed value. Before every scan the script reads the setting
  back and sets it again, with a warning, if something changed it. In the
  demo, with separate Scan powers set, each raw scan's `405 (ON):ScanValue`
  matched the logged power (5.30, 5.49, 5.68 … 8.39), with no warnings.
- **No calibration mode, no saturation model.** On the microscope the
  calibration did not give a usable response. `SATURATION_POWER` and
  `MIN_LOCAL_EXPONENT` went with it, since nothing else can set them.

## Measurements on the microscope (4 Dec 2026)

HeLa OMP25-rsEGFP2, EXC 100 mW, OFF 125 mW, 405 as a 1 ms pulse, 16 × 16 scan,
50 timepoints. Three compensated runs (the previous version of the script,
uncalibrated: exponent 2, 405 from 10 mW up to a 50 mW cap) are compared
against three runs with the 405 fixed at 10 mW. SNR is the mean structure
signal over the background noise of each reconstruction, relative to t5, the
first timepoint after settling.

| | t15 | t20 | t25 | t30 | t40 | t49 |
|---|---|---|---|---|---|---|
| compensated | 0.81 ± 0.05 | 0.75 ± 0.04 | 0.69 ± 0.05 | 0.56 ± 0.06 | 0.34 ± 0.04 | 0.26 ± 0.04 |
| 405 fixed at 10 mW | 0.76 ± 0.02 | 0.67 ± 0.04 | 0.58 ± 0.03 | 0.51 ± 0.04 | 0.40 ± 0.03 | 0.33 ± 0.04 |

- While the 405 rose from 10 to about 30 mW (t13–25), the SNR fell
  1.6 % per timepoint against 2.8 % at a fixed 10 mW. Before the ramp both
  fell alike.
- At the 50 mW cap it fell 5 % per timepoint, twice as fast as at 10 mW.
  From about t35 the compensated runs were darker than the fixed ones: the
  405 spent early was paid for at the end. The payback limit now prevents
  that.
- The SNR stayed above 70 % of t5 for 25 timepoints against 18. It stayed
  above 50 % for 32 against 31, and above 30 % for 45 against about 50.
- The response was weak (exponent about 0.15–0.25 over 10–50 mW), and the
  bleaching per timepoint rose from about 2.5 % at 5–10 mW to 4.5–6 % at
  30 mW and 6–9 % at 50 mW. Hence the lower start, the lower cap and the
  default exponent.
- The 405 was set in whole mW then. At 10 mW those are 10 % steps, so the
  first raise came only once the gap reached about 13 %.

## Earlier development in the demo

The controller was developed in the MoNaLISA demo (`python -m imswitch.demo
monalisa`, rsEGFP2 virtual sample, branch `feat/virtual-sample-improvements`).
That work produced:

- correcting every timepoint instead of every 5, which removes a sawtooth of
  about 13 %;
- the level and bleaching taken from a line fitted over 8 timepoints, each
  converted to the current power through the response;
- `GAIN = 0.5`;
- the fixes to the log and TIFF writing.

The chart shows the version of that time, with its calibrated saturation
model. The calibration worked in the demo but not on the microscope.

![Earlier version vs the original script in the MoNaLISA demo](demo_comparison.png)

## Using it

1. Set `CAMERA`, the laser names and `EXC_POWER` / `OFF_POWER` to yours, in
   the units the Laser widget shows.
2. Set `START_POWER_ACT` and `MAX_POWER_ACT` (default 5 and 30), `NAME` and
   `TIMEPOINTS`, and run.
3. Each correction line shows `limit`, the most 405 the payback allows
   for the next timepoint, and the log has it as `act_power_limit`.

What to expect from 5 to 30 (`simulate.py`, HeLa sample, 30 runs each).
Against the naive run at 5, for 30, 50 and 100 timepoints alike:

| true response exponent | 0.2 | 0.4 | 1.0 |
|---|---|---|---|
| lowest timepoint / naive | 0.99 | 0.99 | 0.99 |
| last timepoint / naive | 1.2 | 1.55 | 1.6 |

In a run of 50 the 405 stays at 5 until about t30, so up to there the run
is the naive one. From there the level stays at about 50 % of the start
(exponent 0.4 or 1.0) or falls more slowly (0.2), while the naive run falls
on to about 32 %. With a sample worse than the two worst-case numbers
(exponent 0.1, or 0.0025 per mW), the last timepoint came out at 0.92–0.98
of the naive run, at any length.

The guarantee is against a constant `START_POWER_ACT`. Holding the starting
level for 50 timepoints is out of reach on this sample unless the exponent
below 10 mW is near 1. From 5 to 30 mW the signal rises only `6 ** exponent`
times (1.4x at 0.2, 2.0x at 0.4), while 44 timepoints of bleaching at 2.6 %
or more cost at least 3.2x. If your runs show that the sample answers the
405 better, or bleaches less from it, raise `WORST_RESPONSE_EXPONENT` or
lower `WORST_BLEACH_PER_POWER`; the 405 then starts to rise earlier.

The script needs `DetectorResult.openRecording()`, which is on `dev` and
`feat/virtual-sample-improvements` but not on `main`.

## Reproducing

Offline, in seconds (the sample models are in the docstring of `simulate.py`):

```bash
python simulate.py
```

The table above, one cell per run (`m` is the sample's true exponent):

```bash
python simulate.py --plant-set m=0.4 --set TIMEPOINTS=100
```

A sample worse than the worst-case numbers:

```bash
python simulate.py --plant-set m=0.1 k2=0.0016
```

Headless in the demo, with a copy of the script set to `CAMERA = 'Camera'`,
`EXC_POWER = 10`, `OFF_POWER = 15` (the demo lasers are in %). This needs a
checkout of `feat/virtual-sample-improvements` on `PYTHONPATH`:

```bash
PYTHONPATH=<checkout with the virtual sample> python run_demo_headless.py my_variant.py
```
