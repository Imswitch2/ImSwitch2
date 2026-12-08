# MoNaLISA timelapse with bleaching compensation

`monalisa_bleach_compensated_timelapse.py` is a Script Runner script. It runs a
MoNaLISA timelapse and sets the 405 (ON) power between timepoints so the
reconstructed intensity stays at a fixed target while the sample bleaches,
up to a cap (`MAX_POWER_ACT`). The docstring at the top of the script
explains the control law and every setting.

## The current version

- **The response is a power law**, `I ~ P ** RESPONSE_EXPONENT`, with a
  default of 0.4. On HeLa OMP25-rsEGFP2 (see below) the exponent was about
  0.15–0.25 between 10 and 50 mW and was not measured below 10 mW. In
  `simulate.py`, 0.4 held the target best across true exponents from 0.2 to
  1. The exponent only sets how fast a gap to the target closes. The steady
  compensation follows the measured bleaching whatever its value.
- **`MAX_POWER_ACT` is the only ceiling**, 30 by default, with
  `START_POWER_ACT` at 5. More 405 adds little signal there and bleaches
  faster.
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
3. Watch the `outlook:` line. Once the fit spans its window, it says how
   much more signal the 405 can still give up to `MAX_POWER_ACT`, and for at
   most how many timepoints that holds the target.

What to expect from 5 to 30 (`simulate.py --plant hela`, 5 runs). If the
exponent below 10 mW is about 0.2, as above it, the 405 reaches 30 at about
t19, and the signal then falls to about 20 % of the target by t29. If it is
0.4, the cap comes at about t28. Either way, the timepoint at which the
script reaches the cap shows how far 30 carries on that sample.

The script needs `DetectorResult.openRecording()`, which is on `dev` and
`feat/virtual-sample-improvements` but not on `main`.

## Reproducing

Offline, in seconds (the sample models are in the docstring of `simulate.py`):

```bash
python simulate.py
```

```bash
python simulate.py --plant-set m=0.5 --hold-until 30
```

```bash
python simulate.py --exponent 1.0 --plant-set m=0.2
```

Headless in the demo, with a copy of the script set to `CAMERA = 'Camera'`,
`EXC_POWER = 10`, `OFF_POWER = 15` (the demo lasers are in %). This needs a
checkout of `feat/virtual-sample-improvements` on `PYTHONPATH`:

```bash
PYTHONPATH=<checkout with the virtual sample> python run_demo_headless.py my_variant.py
```
