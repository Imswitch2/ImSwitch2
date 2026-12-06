# Backlog

Things we decided are worth doing but are not being worked on, and open
ends of finished work. One line each, with enough context to pick it up.
`ROADMAP.md` (repository root) has the milestones; this file has what is
smaller than a milestone or not yet scheduled. It is not part of the
published documentation.

**How to use it.** Add a line when something is deferred; delete the line in
the change that does it (the changelog records what was done). Keep the
reason and where the evidence is; do not keep finished items.

Last reviewed: 2026-12-06.

## Waiting for a decision

- **Laser Scan power in metadata: keep `Value` as the Live power?** Built
  with `ScanValue` beside it (`fix/laser-scan-power-metadata`, on dev, no
  PR). Alternative: `Value` switches to the Scan power for a scan's file.
- **SMLM pixel size order.** A pixel size entered in the panel now beats the
  recording's calibration (it was the reverse, on purpose). Confirm or revert
  (PR #93).
- **Tiling: per-tile metadata in the provenance.** The `tiles.json` manifest
  is recorded; the metadata inside each tile file is not. Closing it means
  opening every tile at load.
- **Leave-one-out residual for every transform fit.** The Beads method shows
  none, and nothing warns when a polynomial is picked with few beads; a cubic
  on 40 beads is about five times worse than an affine over the field
  (`imswitch/imcommon/_test/test_transform_estimation_design.py`).

## Open ends of recent work

- **NI-DAQ scan start freezes the GUI.** A tiling froze for 6.2 s inside
  `nidaqmx.Task('ScanDOTask')` on the STED rig (2026-12-02). Timing is on
  `diag/nidaq-scan-arm-timing`; with its log, either keep the scan's tasks
  alive between tiles or arm scans off the GUI thread.
- **Dock layout restore is slow at start-up.** About 6 s of a 25 s start on
  the STED computer, and 20 to 30 s stalls were logged in the same code
  (pyqtgraph dock containers re-applying style sheets).
- **Recording panel has no status line.** Every recording start failure
  reaches only the log (review of PR #113).
- **Recording Auto mode on setups without a scan widget** is resolved before
  the scan is known, so the scan-aware rule does not apply there.
- **IC4 TIS camera reconnect is untested on hardware**
  (`fix/tis-ic4-reconnect`): device-lost event, reconnect after replug,
  reconnect while another program holds the camera. No PR yet.
- **A shared lifecycle helper for the two TIS managers.** The IC4 plugin
  copies `_TISLifecycle`.
- **Failing test on dev:**
  `test_focus_lock_scan_interlock.py::test_calibration_starts_normally_when_no_scan_is_running`
  since c60bcf9a (the calibration metadata reads the detectors manager, which
  the test's stand-in lacks).
- **Metadata panel:** it cannot get narrower than about 600 px (five buttons
  in a row); tiling and time-tagger recordings have no fixture or picture;
  the detector's colormap is not recorded, so it is not shown.
- **Start-up messages for ImProcess** (skipped plugins, unavailable
  reconstructors) are still log-only.
- **"Reconstruct multidata"** is slightly cut off next to "Reconstruct
  current" at a narrow panel width.
- **Unified Stop, Standa status fields, icons on Windows:** never checked on
  the rigs they were written for.

## Later

- **Workflows:** edit a map or fold body on the canvas; controls and bypass
  inside a body; stacked results spilled to disk instead of memory; MoNaLISA's
  own result views for a looped run; a Python step that reads plain values;
  a one-step "register to reference" processor (the fold example needs three
  steps); a "written with" stamp of plugin versions in a workflow file;
  refuse unknown top-level keys.
- **Transforms: chaining through an intermediate frame** (camera → APD
  pixels → scanner µm). Needs a path search over calibrations, a combined
  quality figure and grid checks along the path; `then()` exists.
- **Transforms: the Apply overlay for polynomial records** still uses only
  the matrix.
- **Reconstructor panels that do not follow the file yet:** none known after
  MoNaLISA, SNOUTY and SMLM; check new reconstructors against the rule.

- **I/O test instrument (NI-DAQ test panel).** An optional expert instrument
  to drive and read the card's lines by hand; plan in
  `plans/io-test-instrument.md`, safety model agreed (2026-12-06). After
  0.5.0. Overlaps with `plans/scanner-calibration-widget.md` P-0.

## Ideas (not planned)

- **Camera calibration (offset, read noise, gain).** A guided routine: dark
  series for per-pixel offset and variance (photon-free, after Diekmann et
  al. 2022), optional light series for a photon transfer curve; a record in
  the calibration store per detector and camera mode, named in every
  recording; an ImProcess step converting counts to photoelectrons, and the
  SMLM localiser using the variance map. Today:
  `scripts/workflows/wfs/11_scmos_dark_current_calibration.py` writes dark
  maps for one camera, nothing measures gain, nothing applies a map. Not
  cheap; wanted, low priority (2026-12-03).

## Before release 0.5.0

- Version bump through 0.5.0rc1, changelog pass, regenerate the stale
  `docs/images/auto/FocusLockWidget.png`.
- Grouped pull requests from dev to main: transforms and calibrations,
  workflow core and smart pipeline, tiling and focus lock, timelapse mosaic,
  viewer and welcome screen, Metadata panel, diagnostics, design branch.
- Then #75 (clean-up), then #100 (Time Tagger) and #88 (session).
