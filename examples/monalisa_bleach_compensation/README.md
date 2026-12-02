# MoNaLISA timelapse with bleaching compensation

`monalisa_bleach_compensated_timelapse.py` is a Script Runner script. It runs a
MoNaLISA timelapse and sets the 405 (ON) power between timepoints so the
reconstructed intensity stays at a fixed target while the sample bleaches. It
is the earlier version of the script, tuned and tested in the MoNaLISA demo
(`python -m imswitch.demo monalisa`, rsEGFP2 virtual sample).

![Original vs improved script in the MoNaLISA demo](demo_comparison.png)

## What changed, and why

All figures come from the demo: the shipped setup with EXC 10 %, OFF 15 %, the
default 324-frame scan, the camera cropped to 256 x 256, 50 timepoints.

1. **The 405 response saturates, and the script now models it.** The earlier
   version used one exponent everywhere (`I ~ P**2`). In the demo the local
   exponent is about 0.75 at 2.5 % and falls to 0.55 at 10 %, 0.38 at 20 %,
   0.18 at 40 % and 0.04 at 80 %. The script now uses
   `f(P) = 1 - exp(-(P / SATURATION_POWER) ** RESPONSE_EXPONENT)`. With
   `SATURATION_POWER = None` this is the old power law.
2. **The power is corrected every timepoint, not every 5.** In blocks of 5, the
   level sags by 5 timepoints' bleaching inside every block: a sawtooth of
   about 13 % in the demo. Correcting every timepoint needs a less noisy level
   estimate, which is why the level now comes from a line fitted over 8
   timepoints (`BLEACH_WINDOW`). Each intensity is first converted to the
   current power through `f`, so power changes inside the window do not read
   as bleaching. `GAIN = 0.5` trades a slightly slower correction for
   tolerance of an exponent up to about 4x too small; at `GAIN = 1` that case
   oscillates.
3. **A saturation limit.** rsEGFP2 fatigues with the 405 dose. In the demo,
   one scan pair at 80 % costs 15 % of the sample against 5 % at 5 %, while
   80 % adds almost no signal. The earlier version escalated to
   `MAX_POWER_ACT` and burned the sample there: 2 % of the target left at the
   end. The script now never raises the 405 where 1 % more power gives less
   than `MIN_LOCAL_EXPONENT` = 0.25 % more signal. It says when the target is
   out of reach and holds that power.
4. **A calibration that brackets every power with a reference scan.** The
   bleaching of the calibration itself grows with the power, so it is divided
   out where it happened, not as one average rate. The calibration fits the
   response and prints `RESPONSE_EXPONENT` and `SATURATION_POWER` ready to
   paste in, plus the saturation limit and the loss per scan at each power. In
   the demo two calibrations agreed: 0.84 / 13.1 % and 0.85 / 12.6 %.
5. **An outlook.** Once the fit spans its window, the script prints how much
   more signal the 405 can still give and, at the measured bleaching, for at
   most how many timepoints that holds the target. This tells you early
   whether `START_POWER_ACT` and `TARGET_FRACTION` can carry the run.
6. **Fixes.**
   - With `SAVE_RAW = False`, the `finally` block wrote the TIFF into a
     recording folder nobody had created. The run then failed at the end and
     the CSV log was lost.
   - The log is now written row by row, so a cancelled or crashed run keeps
     what it measured.
   - The controller is a pure `Planner` class, so `simulate.py` runs exactly
     the code the microscope runs.

## Demo results

405 start power 5 %. The "first > 5 % off target" timepoint counts from t = 7,
the first timepoint after settling and reference.

| run | rms off target, t 7–29 | timepoints within ±5 % (of 43) | first > 5 % off target | 405 max | last timepoint |
|---|---|---|---|---|---|
| earlier script | 12.6 % | 3 | t = 9 | 35.7 % | 53 % |
| new script, uncalibrated (exponent 2) | 4.7 % | 16 | t = 11 | 100 % | 28 % |
| new script, calibrated (0.84, 13.1) | **1.0 %** | **28** | **t = 35** | 31.3 % | 40 % |
| same, second run | 0.9 % | 28 | t = 35 | 31.3 % | 41 % |

With a 15 % start, the demo sample is already 67 % saturated, so there is
little left to compensate with. The earlier script held 2 timepoints within
±5 % and ended at 2 % of the target, with the 405 at 100 %. The new one held 7
and ended at 11 %, with the 405 at the limit of 31 %.

Rechecked after the demo model changed (feat/virtual-sample-improvements
`5bdf9bb3`, "a MoNaLISA scan dims as it runs"), all six runs again:

- The calibration gives 0.86 / 12.2 %.
- Calibrated at a 5 % start: rms 0.8 %, 28 of 43 timepoints within ±5 %,
  held to t = 34.
- At a 15 % start: 6 of 43.
- The earlier script: rms 12.3 % at 5 %, 33.3 % at 15 %.

All of this is the same as before within run-to-run noise. Absolute
intensities are about 7 % lower, since a scan now dims as it runs.

The earlier script ends higher at a 5 % start (53 % against 40 %). That is
because it never held the target, so it spent less sample doing so. Holding
the level costs sample. A lower `TARGET_FRACTION` or `START_POWER_ACT` buys
more timepoints at target.

## Using it

1. On a spot next to the one you will image, set
   `CALIBRATION_POWERS = [2, 5, 10, 20, 40, 80]` (or your range) and run.
   Copy the printed `RESPONSE_EXPONENT` and `SATURATION_POWER` into the script.
2. Set `START_POWER_ACT` well below the printed saturation limit, empty
   `CALIBRATION_POWERS` and run the timelapse. Watch the `outlook:` line.

The script needs `DetectorResult.openRecording()`, which is on `dev` and
`feat/virtual-sample-improvements` but not on `main`.

The results above also need the demo of `feat/virtual-sample-improvements`:
the rsEGFP2 sample that fatigues with the 405 dose, its photon budget, and
lasers calibrated in %. At the time of writing, `dev`'s MoNaLISA demo has
none of these. Its sample does not bleach (no `bleachHalfLifeS` in the
setup), and its lasers are set in volts (0–5 V). The script runs there, but
it has nothing to compensate.

## Reproducing

Headless, in the demo:

```bash
PYTHONPATH=<checkout with the virtual sample> python run_demo_headless.py my_variant.py
```

Use a copy of the script with `CAMERA = 'Camera'`, `EXC_POWER = 10`,
`OFF_POWER = 15`; the demo lasers are in %. A 50-timepoint run takes about
4 minutes at the default 256 x 256 crop.

Offline, in seconds (the sample model is fitted to the demo; see the
docstring):

```bash
python simulate.py --start 5 --exponent 0.84 --saturation 13.1
```

```bash
python simulate.py --start 5 --exponent 0.84 --saturation 13.1 --set CORRECT_EVERY=5 GAIN=1.0
```

```bash
python simulate.py --plant slow --start 5 --hold-until 50
```
