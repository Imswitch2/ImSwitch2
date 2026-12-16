# Calibrations from ImControl

Status: **built on `claude/project-thread-tqp1sk`** (2026-12-16), tested on mock
setups only; rig checks open (below). Supersedes nothing: it finishes
`transient-instruments-step-scans.md`, which made the measurement runs.

## What was missing

Lenny's ask: calibrations (laser power, polarisation states) should be doable
from ImControl, not only from ImScripting; the polarisation procedure (two
rotators through all angle combinations, a reconstructor, then "I want this
polarisation" and the rotators turn there) never really worked.

What exists on main: instruments as transient setup devices, a measurement
run engine, the PM100 / PAX1000 drivers, `measureLaserPowerLut`,
`measureRotatorGrid`, the `polarisation-map` reconstructor in ImProcess, and
the Hardware → Calibrations… window for laser power calibrations. So the
pieces were there; these gaps were not:

1. **Nothing in the GUI measured anything.** Both runs were script-only; the
   Instruments panel only showed readings.
2. **The polarisation result was a table of eleven fixed targets** (H, V,
   ±45°, circular, 10° steps) with the best *measured* angle pair, exported as
   JSON that no code read. There was no way to ask for a state in between, and
   no model: angle zero of a mount is arbitrary, so the table says nothing
   about neighbouring angles.
3. **Nothing applied a polarisation calibration.** Laser power calibrations
   are loaded by the laser manager; polarisation ones had no consumer.
4. The older routes are known-fragile: the QWP/HWP sweep of the WFS
   `CalibrationWorkflow` needs a polarisation camera, and the Rotation Scan
   panel is flagged experimental ("a new polarization calibration cannot be
   recorded"). The original ImScripting scripts are not in this repository, so
   the exact failure of that script is not established; the design plans
   (`calibration-tools.md` §8) list what the helper code got wrong:
   radians read as degrees, the PAX returning the same packet for a whole
   waveplate revolution (stale samples counted as measurements), "first USB
   instrument" opened when a PM100 and a PAX share the bus, and handedness
   sign unverified. The run engine already guards these; the loop from
   measurement to *use* did not exist.

## Design

One shape for every calibration: **measure (a run) → fit → store → apply**.

- **Model** (`imcontrol/model/calibrations/polarisation.py`, Qt-free):
  `PolarisationCalibration.from_run_file` aggregates each point as a Stokes
  vector (never averaging angles), fits a two-retarder Mueller model
  (retardances, zero offsets, input polarisation) with
  `imcommon/algorithms/polarisation.fit_two_plate_model`, tries both beam
  orders of the two rotators, keeps the measured states, the fit residual,
  wavelength, polarimeter identity, simulated / verified flags.
  `angles_for(ψ, χ)` solves the model (coarse grid, refined, seeded with the
  measured angle pairs) and **refuses** states the plates cannot reach within
  a tolerance. Stored as `*.polcal.json` beside the laser calibrations.
- **API** (on `InstrumentsController`, so scripts and the window share one
  code path): `measurePolarisationCalibration`, `getPolarisationCalibrations`,
  `setPolarisation(id, ψ, χ, polarimeter=)` (moves, reads back, reports the
  distance). Moves go through the audited rotator controls and the resource
  registry, so a run or script holding the rotators refuses it.
- **Window** (`CalibrationRunWidget` / `CalibrationRunController`, Hardware →
  Measure calibration…): *Polarisation* tab (choose rotators, polarimeter,
  light source, step; Measure / Stop; then the state form with H, V, ±45°,
  right and left circular presets) and *Laser power* tab (laser, meter, drive
  range from the laser's own range, confirm-dark dialog, result imported into
  the calibration store). Runs are on a background thread, stoppable, with
  progress; the window decides nothing.

Why not a general "calibration tool" plugin system: the first plan
(`calibration-tools.md`) was superseded for good reason; one more
registry would duplicate instruments and runs. New calibrations (a detector
wavelength-to-pixel map, a stage-axis scale) should add a *measure* function
and a *record kind* the same way, and a tab or a section here.

## Not done / needs the rig

- Real PAX1000 and rotators: timing verification (the window offers an
  explicit "accept unverified timing" box, which also marks the calibration),
  handedness convention (`RCP_SIGN`) and the PAX power unit.
- Power calibration still needs a real NI-DAQ / AOTF laser; mock lasers are
  refused by design, so that tab is covered by the existing `laser_lut` tests,
  not by an end-to-end window test.
- Only two-plate (retarder, retarder) systems are fitted. A rotating
  polariser or a liquid-crystal retarder would be another model class with the
  same `angles_for` contract.
- A calibration is not yet looked up automatically by lasers/scans ("use this
  state for the 488 line"); the Calibrations window does not list polarisation
  calibrations yet; ImProcess still shows only the fixed-target map.
- Applying a power calibration as "target power in mW" in the laser panel is
  the open item of `calibration-tools.md` §9.
