Current State and Known Issues
==============================

This page summarizes where ImSwitch2 stands as of 17 October 2026. It is a
quick orientation for maintainers, contributors and coding agents before
starting new work.  It replaces the milestone roadmap of the migration from
ImSwitch, whose milestones are done or were dropped; the items still open are
listed under *Open work* below.

Validation Baseline
-------------------

Every pull request runs the linter and the no-hardware tests in three lanes
(``unit``, ``improcess`` and ``core``); :doc:`contributing` gives the command
that runs them locally the way CI does.  Tests that need a display
(``imswitch/imcontrol/_test/ui`` and ``imswitch/test_no_hardware_ui_smoke.py``)
are not in CI; they run in the manually started ``imswitch-test`` workflow or
locally.  ``imswitch/improcess/_test/test_snouty.py`` is excluded from CI
because of a known failure in the SNOUTY CPU deskew.

These tests validate configuration parsing, mock and simulated manager
construction, controller and model contracts, and no-hardware workflow logic.
They do not validate physical hardware safety, timing, laser emission, stage
movement, or DAQ output. See :doc:`no-hardware-validation` for the detailed
workflow.

Where the Project Is
--------------------

ImSwitch2 runs the microscopes it was built for.  The real-world setup
validation planned during the migration from ImSwitch — the etSTED,
MoNaLISA 1 and 2, WidefieldSTARSS and SNOUTY rigs — has been carried out
successfully.  Every pull request is reviewed by at least one person besides
its author, and that reviewer is a maintainer who tests it on their own
microscope before it merges.  The main open workstream is the scanning engine work
(the scan engines and the Expert scan panel are on ``main``; their rig test
plan is ``docs/design/plans/scan-engines-rig-test-plan.md``) and the remaining
galvo/DAQ items below.

Known Issues and Limitations
----------------------------

Hardware validation
~~~~~~~~~~~~~~~~~~~

The no-hardware tests in CI do not exercise physical timing, laser emission,
stage movement or DAQ output, so anything that times lasers, scans, triggers
or stage moves is covered by the maintainer review on a real microscope
described above.  Those rig runs are not yet written up in the
documentation.  The FLIM re-test on the etSTED rig (the lifetime from each
fit method on a reference dye) still awaits its rig session; the protocol and
tooling are ready (:doc:`timetagger/validation`, tutorial ``timetagger/10``
with ``EXTENDED = True``, sign-off log ``docs/setup-validation/etsted.md``).

Scanning and galvo modernization
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

This is red-zone work. Open issues include the detector-sync offset
(``phase_delay`` is applied on the detector side by the APD and PMT managers
but not to the ``line_clock`` the TimeTagger follows), the linestep
``line_clock`` count, and galvo trajectory magic numbers.  These must be
addressed with narrow no-hardware tests first and physical hardware
verification before enabling behavior changes.

The linestep count: ``__generate_all_clocks`` tiles ``line_clock`` for the
physical number of lines, but an Advanced scan with more than one line step
has that many line periods per line, so the clock has too few edges.  Until
it is fixed, ``SwabianTimeTaggerManager`` refuses such scans with an error
naming this item.  The card-side half of the detector-sync fix is in place:
``lineClockDelayPs`` (positive starts the pixel-marker pattern later, for an
early clock; negative sets an input delay on the card, for a late one) and
``pixelPatternOffsetPs``, so that the frame edge leads pixel 0; tutorial
``timetagger/09`` measures the delay from the FLIM-versus-APD shift.  Fixing
the clock count lifts the refusal.

Two related ``GalvoScanDesigner`` defects were measured on 2026-09-25, by
comparing the generated waveform at each pixel's read time with the nominal
pixel grid:

- **Pixel pitch.** The swept fast axis realizes a pitch about 0.6 % (40 µs
  dwell) to 1 % (20 µs) larger than the requested step. The line is centred
  correctly, so pixels drift from the nominal grid towards both ends. Images
  are therefore slightly larger in reality than their recorded OME pixel size
  says.
- **Read offset.** For a line length that is not a whole number of steps
  (10 µm at 0.3 µm), the first pixel is read about 0.7 pixel before the sweep
  reaches its start, while the mirror is still accelerating.

Both are pinned as strict expected failures in
``imswitch/imcontrol/_test/unit/test_scan_frame_geometry.py``. Fixing them
changes the waveforms of every galvo scan, so it is separate work.

**Loading a scan into the Advanced panel merges instead of replacing**
(found 2026-09-29). ``AdvancedScanParameterSerializer.apply`` sets line-step
enables and pulse windows only for the TTL devices a scan names, and leaves
every other device as it was. The Advanced panel's own saved files name only
the lasers the scan fires. So loading a scan that fires 405 into an Advanced
panel where 488 is ticked leaves 488 ticked, and the loaded scan fires 488
too. The SimplePointScan panel's scans name every TTL device (the ones they
do not fire, switched off), so they load exactly; Advanced's own files and
the serializer are unchanged, as fixing it changes how Advanced loads.

Communication backbone
~~~~~~~~~~~~~~~~~~~~~~

The signals nothing emitted or listened to, the unused domain alias groups,
the request/response signal pairs for scan parameters and scan frequency (now
``ScanWorkflowService`` calls that return the data), the event-triggered
initiate flags and EtSnouty's private clock tick were removed in October 2026.
``CommunicationChannel`` still carries coordination that belongs in services:
the scan-source, BeadRec accessor and focus-lock registries. Signals exposed
through ``signals()`` are public API and change only with the scripting docs;
``sigSaveFocus`` is one of them although nothing emits it yet (a maintainer
decision: emit it from the focus lock or drop it from ``signals()``).

Event-triggered workflows
~~~~~~~~~~~~~~~~~~~~~~~~~

EtSTED and EtMonalisa share the core event-triggered implementation, which is
covered by no-hardware contract tests and runs on the etSTED and MoNaLISA
rigs.  Changes to it still need a rig run before they merge: these workflows
involve lasers, scans, microscope stand state and DAQ-triggered acquisition.

Widget layout
~~~~~~~~~~~~~

Several widgets still contain legitimate but review-worthy fixed sizes, graph
heights, and dense grid layouts. Broader layout modernization should be done
widget-by-widget with screenshots or constrained-viewport smoke tests.  The
BeadRec widget still starts and stops with a *Run* checkbox rather than
Start/Stop buttons.

Open work
~~~~~~~~~

Carried over from the migration roadmap; each is a candidate, not a
commitment.

* **Scanning.** Detector sync and the linestep ``line_clock`` count (above);
  a jerk-limited raster in place of the fixed acceleration points
  (``test_galvo_jerk_limit.py`` is skipped: it was written against an API
  that does not exist); galvo position-feedback pixel binning, a sinusoidal
  fast axis and an automatic lag calibration; a DAQ safety layer (voltage
  limits enforced, scan parameters validated in ``SetupInfo``, recovery from
  DAQ failures).
* **Point-scan performance.** Per-line ``d2Step`` event batching, the
  display-frame path and a configurable TimeTagger preview cadence; all
  rig-gated (``docs/design/plans/pointscan-confocal-sted-performance.md``).
* **Recording.** A hard RAM cap for ``SaveMode.RAM`` and an in-memory Zarr
  store; producer-driven acquisition (``ChunkBroker``) is parked; a
  scan-source abort for scan-driven detectors (``NidaqManager`` has no
  ``abortScan``).
* **Tiling.** The per-tile recording session is never opened: the session
  lookup reads a name-mangled attribute and always yields ``None``, so tiling
  falls back to snapshots (``TilingController``; fix the lookup together with
  explicit session ownership).
* **Scan metadata.** ImControl still writes the legacy ``ScanStage:*`` /
  ``ScanTTL:*`` attributes beside the acquisition layout; stopping that behind
  a setup flag is open and needs a maintainer decision.  The unimplemented
  acquisition-order specification likewise awaits adopt-or-reject.
* **Config editor.** The ``validate-setup`` command does not pass the widget and
  ImProcess-id context the editor uses, so it reports less than the editor.
* **ImProcess.** Container-persisted result identity and a processing step
  list in result metadata (both need one central save path); lazy results
  (Dask-backed ``ProcessingResult``).
* **Target timelapse.** Operator UI and controller adapters for the existing
  target-list / event-probe workflow models.
* **Scanner calibration.** A widget for driving scanner DACs by hand
  (not started).
* **CI.** Marker-based selection, a UI-test lane and removing the Snouty
  ignore.
* **Napari layers.** Create live-view layers lazily per detector instead of
  one per ``forAcquisition`` detector at startup.
* **Device plugins.** Publish the plugin packages under ``examples/plugins``
  to PyPI, then remove the in-tree copies.
* **SMLM.** 3D (astigmatic) fitting and throughput-oriented localization.
* **Setup validation write-up.** The per-rig validation is done; recording
  it (what was run, on which commit) in the documentation is not.

The design notes for work in progress are in ``docs/design/plans/`` in the
repository; they are working notes, not part of this documentation.

Rules for New Work
------------------

Before starting a task:

1. Check the red-zone rules in :ref:`red-zone-work`
2. Prefer no-hardware tests first
3. Keep changes narrowly scoped
4. Do not remove compatibility signals or public APIs without review
5. Document risks in PR descriptions for any hardware-adjacent change
