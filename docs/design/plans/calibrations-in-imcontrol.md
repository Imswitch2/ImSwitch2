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
- Power calibration on a real NI-DAQ / AOTF laser and a real PM100 (the zero
  command and timing are still rig gates of the instruments plan).
- Only two-plate (retarder, retarder) systems are fitted. A rotating
  polariser or a liquid-crystal retarder would be another model class with the
  same `angles_for` contract.
- Done after the first push: the Calibrations window lists polarisation
  calibrations (group *Polarisation*, details pane with the fit); ImProcess's
  polarisation map fits the same two-waveplate model, shows the reachable
  states as a grey layer, adds a model column per target (angles that make it
  and the model's error) and exports the model; the Laser power tab has an
  end-to-end test on a real `NidaqLaserManager` with a fake DAQ and a power
  meter that sees its light (mock lasers stay refused in production).
- **Choosing a calibration automatically in scans: design note, not built.**
  A scan would need to know which waveplate pair sits in front of which
  laser path, so a scan step could say "excitation: linear 30°" and the
  scheduler call `setPolarisation` before the step. That mapping (rotator
  pair + polarimeter plane + wavelength → calibration id) is setup knowledge:
  proposed as an optional `polarisationCalibration` reference on the rotator
  entries in the setup file (like `calibrationId` on lasers), resolved at start
  and refused if the wavelength differs from the lasers in use. Not simple
  enough to do without Lenny deciding where in the scan UI the state is chosen.
- Applying a power calibration as "target power in mW" in the laser panel is
  the open item of `calibration-tools.md` §9.

## Positioner scale (added 2026-12-16 at Lenny's suggestion)

Distance per volt of a normal positioner, via a camera: step, image, measure
the shift (`model/calibrations/positioner_scale.py`: phase correlation,
slope through the origin, direction in the image, linearity; refused when the
image stops being recognisable, when the step leaves the range, when the
camera delivers no new frames, or when the detector is scan-driven, since its
pixel size derives from the positioner). Applying is `NidaqPositionerManager
.setConversionFactor` (the voltage stays, the reported position is
re-expressed) and an atomic edit of `managerProperties.conversionFactor` in
the setup file. The existing image *transform* calibration was not reused:
it registers two images with a general transform (rotation, flip, scale) to
map camera to scan coordinates; here only the shift matters and the camera's
own pixel size is the ruler, so a shift estimate is enough. Not done:
two-axis positioners (run once per axis; the direction in the image is
reported), and positioners other than NI-DAQ get the measured factor but no
apply (they have no `conversionFactor`); real-camera and real-stage checks.

## Polarisation states in scans (Lenny, 2026-12-17)

Decision (Lenny): a polarisation state is a **named rotator position**
(the existing `namedPositions` of the rotator entries), optionally part of a
setup mode for the rotator group; "do both" for the equal-angle problem.
Built: `savePolarisationStates` (positions `pol-<name>` on both rotators),
`RotatorNamedPositionInfo.matchByAngle` (false: a command-only position,
excluded from the overlap rule and from readback matching, so H, +45 and
circular may share a plate angle), and `savePolarisationModes` (one setup
mode per state, in a "Polarisation" group scoped to the rotators' position
items, following the named position with the angle as fallback). Rotator
capture in setup modes already existed (`RotatorController` state items
`rotator/<name>/position`, follow bindings); what was missing was creating
the modes from a calibration. Not done: showing a state name in the Rotator
panel (readback cannot name a state; the polarimeter can).
