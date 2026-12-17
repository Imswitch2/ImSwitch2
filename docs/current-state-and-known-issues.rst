Current State and Known Issues
==============================

This page summarizes where ImSwitch2 stands as of 17 October 2026. It is a
quick orientation for maintainers, contributors and coding agents before
starting new work.  It replaces the milestone roadmap of the migration from
ImSwitch, whose milestones are done or were dropped; the items still open are
listed under *Open work* below.

Validation Baseline
-------------------

Every pull request runs the linter and the no-hardware tests in four lanes
(``unit``, ``improcess``, ``core`` and ``slm``); the first three use only the
base test dependencies, and the SLM lane adds the released optional SLMCore
package. :doc:`no-hardware-validation` gives the local commands.  Tests that need a display
(``imswitch/imcontrol/_test/ui`` and ``imswitch/test_no_hardware_ui_smoke.py``)
are not in CI; they run in the manually started ``imswitch-test`` workflow or
locally.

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

.. _what-0-4-0-does-not-do:

What 0.4.0 Does Not Do
----------------------

Read this before planning an experiment around ImSwitch2 0.4.0.  Each of
these is a capability a user of another acquisition program may expect and
will not find; none is a defect of something that is there.

**One description of a whole experiment.**  There is no single place to say
"these channels, this Z range, these time points, these positions" and get
one dataset.  Z-stack, time lapse, tiling and multi-colour are separate
panels and workflows that combine in fixed pairs only: a time lapse of camera
frames, of one scan or of a tiling (:doc:`timelapse`).  In particular:

- A time lapse has one illumination state per timepoint; a channel sequence
  (488 nm then 640 nm at each timepoint) is not supported.
- On a camera rig without a hardware-timed scan engine, a Z-stack is run from
  a script (:doc:`zstack-workflow`), not from a panel.  The Expert scan panel
  (:doc:`expert-scanning`) nests timepoints, cycles, planes, tiles and positions in
  one program, but only on a hardware-timed scan engine.
- The Tiling targets list is the only position list, and no other
  acquisition reads it.

**Hardware beyond the microscopes it was built on.**  The device managers
cover the hardware of the maintainers' rigs (the *Devices* pages list them).
There is no bridge to Micro-Manager's device adapters, no objective concept
(the pixel size is one fixed value per camera, ``cameraPixelSizeUm``), and no
filter wheel, shutter or objective turret device of its own: the only
multi-position device kind is the flip mirror, for Thorlabs MFF mounts.
Other hardware needs a device plugin (:doc:`devices/plugins`,
:doc:`adding-device-support`).

**Remote control as a feature.**  The remote server (``pyroServerInfo`` in
:doc:`setupinfo-reference`) is experimental.  It is off by default and
listens on this computer only; it has no authentication, every REST route is
a GET, including those that move hardware, and no client package or example
ships with it.  ImSwitch2 has no headless mode and no command-line option
that runs a script and exits.  For work away from the microscope, use a
remote desktop.

The REST routes are served on the Pyro port plus 1000.  A user error (an
unknown name, a bad value) answers ``400`` with its message, not a bare
``500``; a result that cannot be sent answers ``501``; failures are logged.
Arrays are returned as lists and NaN as ``null``.  ``/openapi.json`` lists the
routes; the interactive ``/docs`` page loads its scripts from a CDN and needs
internet access on the machine that opens it.

**Panels that ship unfinished.**  Rotation scan, BF timelapse and the
correction collar (``MotCorr``) panels are experimental and do not work as
they stand; :doc:`gui` says what fails in each.  The Config Studio's widget
picker marks them *(experimental)*, ImControl logs a warning when a setup
lists one, and no shipped setup does.  The ImProcess Denoise processor needs
a model you trained yourself: none is shipped and none can be downloaded
(:doc:`improcess`).

Combined acquisition and wider hardware support are on the roadmap after
0.4.0.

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

This is red-zone work. Open issues include the Time Tagger's line steps
(below) and galvo trajectory magic numbers.  (The detector-sync offset is
gone: the NI-DAQ plays every digital line, the line and frame clocks the
Time Tagger follows included, later by the scan's phase delay.)  These must be
addressed with narrow no-hardware tests first and physical hardware
verification before enabling behavior changes.

Line steps and the Time Tagger: the TTL designer emits one ``line_clock``
edge per line step (``Ny*S`` for ``S`` line steps), but the FLIM image has no
line-step axis yet, so ``SwabianTimeTaggerManager`` refuses a scan with more
than one line step.  The card-side half of the detector-sync fix is in
place: ``timeTagger.lineClockDelayPs`` (what remains after the scan's phase
delay, such as a long cable; positive starts the pixel-marker pattern later,
negative sets an input delay on the card) and ``pixelPatternOffsetPs``, so
that the frame edge leads pixel 0; tutorial ``timetagger/09`` measures the
delay from the FLIM-versus-APD shift.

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

* **Scanning.** A line-step axis in the FLIM image (above);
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
* **Tiling.** Tiles are saved as snapshots, one file per tile and position,
  with the acquisition settings; this is the supported format. The per-tile
  recording session path in ``TilingController`` is dormant and deferred until
  after 0.4.0: it needs tiling to own a recording session that starts the
  recording lapse, not only a working controller lookup.
* **Scan metadata.** ImControl still writes the legacy ``ScanStage:*`` /
  ``ScanTTL:*`` attributes beside the acquisition layout; stopping that behind
  a setup flag is open and needs a maintainer decision.  The unimplemented
  acquisition-order specification likewise awaits adopt-or-reject.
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
