Mock Infrastructure
====================

ImSwitch2 can run most of its device managers against **mock/simulated
implementations** instead of physical hardware. This page is an inventory of
what exists today, how each mock is enabled, and what it deliberately does
not simulate. It complements :doc:`no-hardware-validation`, which documents
the *test policy* around hardware-free runs; this page documents the
*mechanisms* that policy relies on.

.. important::

   Mocking exists for development, CI, and no-hardware validation. It is not
   a hardware safety layer and it is not a physics simulation of a real
   microscope. Synthetic data is plausible, not accurate.

Why mocks exist
----------------

* Let contributors run and develop ImSwitch2 without owning the referenced
  hardware.
* Let CI validate configuration parsing, manager construction, controller
  logic, and workflow orchestration (see :doc:`no-hardware-validation`).
* Give the live-recording / live-reconstruction work a repeatable,
  hardware-free way to exercise the record → watch-folder → reconstruction
  loop.
* Let scan-triggered recording (ScanOnce/ScanLapse) be debugged without a
  connected NI-DAQ or camera.

There is no single ``MockDeviceProtocol`` that every family implements.
Mocking grew organically per device family, so the enablement convention and
the fidelity of each mock differ. That inconsistency is itself tracked below
under Limitations.

Mock inventory by device family
--------------------------------

The policy (``docs/design/plans/device-reconnect-2.0.md``, section 4.0):

* **Startup never crashes, and what did not start is reported.** A device that
  fails is listed in the log at startup, in a notice in the main window, and
  in Hardware status. A device whose manager cannot even be constructed (a
  vendor library that does not load, a setup error) is logged with its
  traceback, left out of its group, and reported as an error; the other
  devices still start.
* **Detectors fall back to a reported mock.** An acquisition needs a
  detector, so a camera that cannot be opened is replaced by a mock whose
  model name starts with ``MOCK (real camera not connected)``, whose
  recordings carry ``recording:detector_simulated`` and the reason, and which
  the camera's reconnect replaces by the real one. ``useMockOnFailure: false``
  opts out (the detector is left out and reported).
* **Everything else is absent, not mocked.** A laser, stage, rotator, flip
  mirror, pulse generator, SLM or stand that cannot be opened is not
  connected: its panel is greyed with the reason, commands are refused, and
  Hardware status reconnects it without a restart. A mock is used only where
  the setup configures one (a ``Mock*Manager``, a ``MOCK_`` serial,
  ``simulation: true``) or opts in with ``useMockOnFailure: true``. A device
  on a serial transport that failed to open is not usable either.

Every device kind above takes ``useMockOnFailure: true`` as the explicit
opt-in for a reported mock; a ``MOCK_`` serial or port and ``simulation: true``
are configured mocks and are not failures. A device that is not there never
becomes a mock on its own (lasers, stages, rotators, SLMs, stands, flip
mirrors); a reconnect from Hardware status brings it back OFF / unmoved.

Detectors
~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 20 25 40 15

   * - Manager
     - Mock class
     - How it's enabled
     - Trigger-aware?
   * - ``AVManager``
     - ``MockCameraTIS`` (``imswitch.imcontrol.model.interfaces.tiscamera_mock``)
     - A ``cameraListIndex`` starting with ``mock`` configures the mock (the
       camera the shipped no-hardware setups use). A real camera that fails
       to open falls back to the mock unless ``useMockOnFailure`` is
       ``false``; then startup reports a device-named error and the camera is
       left out.
     - No (free-runs).
   * - ``PiCamManager``
     - ``MockCameraTIS``
     - Same rule as ``AVManager``: a ``cameraHost`` starting with ``mock``, or
       a failed real camera with ``useMockOnFailure`` true (the default).
     - No (free-runs).
   * - ``TISManager``
     - ``MockCameraTIS``
     - Automatic fallback: loaded whenever the real camera fails to
       initialize, for example with ``"cameraListIndex": "mock"``.
     - No (free-runs).
   * - ``HamamatsuManager``
     - ``MockHamamatsu`` (``imswitch.imcontrol.model.interfaces.hamamatsu_mock``)
     - Same fallback pattern; ``"cameraListIndex": "mock"``.
     - Yes. ``mockTrigger(n)`` queues externally-triggered frames;
       ``getFrames()`` drains the queue in external-trigger mode and only
       free-runs on wall-clock in internal-trigger mode. Emits ``uint16``.
   * - ``PhotometricsManager``
     - ``MockPhotometrics`` (``imswitch.imcontrol.model.interfaces.photometrics_mock``)
     - ``"cameraListIndex": "mock"`` configures it; a real camera that fails
       to open falls back to it unless ``useMockOnFailure`` is ``false`` (then
       a device-named startup error, camera left out).
     - Not in a simulated scan. The mock itself queues frames with
       ``mockTrigger(n)`` in either external trigger mode and free-runs on
       wall-clock at the exposure cadence with the internal trigger, but
       ``PhotometricsManager`` does not connect it to the simulated scan's
       frame triggers, so nothing calls ``mockTrigger``. Emits ``uint16``.
   * - ``ThorCamTSIManager``
     - ``MockThorTSICamera``
     - A ``cameraSerial`` starting with ``MOCK_`` configures it; a real
       camera that fails to open falls back to it unless ``useMockOnFailure``
       is ``false`` (then a device-named startup error, camera left out).
     - Partial — the repository note
       ``docs/advanced_scan_triggered_recording_audit.md`` (not part of the
       published documentation) audits this manager's mock/real
       triggered-recording paths.
   * - ``SwabianTimeTaggerManager``
     - ``MockTimeTaggerApi`` / ``MockTimeTagger``
       (``imswitch.imcontrol.model.interfaces.timetagger_mock``) — a stand-in
       for the vendor ``TimeTagger`` module and the card it opens, held by
       the shared ``TimeTaggerManager`` (the setup's ``timeTagger`` block).
     - ``"simulation": true`` in the ``timeTagger`` block; or
       ``"useMockOnFailure": true`` there when the library or card is
       missing, honoured only while ``nidaq.simulation`` is also true.
     - Yes. A ``SignalModel`` behind the card has two regimes: a *parked
       beam* (a photon rate with one lifetime, an IRF, dark counts and
       afterpulsing, the sync at its rep rate) for the device-level
       tutorials, and *scanning*, where the shared ``TimeTaggerManager``
       feeds the card the scan designer's own ``line_clock`` and
       ``frame_start_clock`` waveforms as edge timestamps at
       ``sigScanBuilt`` and ``Flim`` draws a Poisson TCSPC cube from the
       sample's rate and lifetime maps (``timeTagger.mockSample``: beads
       with two lifetimes, uniform, or a gradient). Trigger levels and
       polarity, dead time, the card's USB tag budget (overflows) and the
       conditional filter (which reverses the TCSPC direction) are
       modelled; ``timeTagger.mockFaults`` breaks the line clock, delays
       it (``line_delay_ps``: how late the clock reaches the card, negative
       = early), flips the sync polarity, kills the photons or changes the
       rep rate or the card model on purpose. While a scan runs the scan
       inputs count, period and skew from the loaded edges as the card
       would (``Counter``, ``TimeDifferences``, ``Histogram`` between two
       clocks, ``Scope``), timed from ``sigScanStarted`` so a measurement
       sees the edges that fall into its window; ``sample_truth`` and
       ``set_fault`` are the hooks tutorial 09 uses. Analytic or seeded: no thread,
       no wall clock. With an ``inputs`` block every detector input images a
       sample of its own (its ``mockSample``, else the block's: the first
       detector input the preset itself, each further one the preset's
       lifetimes plus 0.75 ns per input and a brightness pattern of its own),
       so images from two inputs differ and a cross-wired detector is
       caught; ``sample_truth(ny, nx, channel)`` gives each one's truth.
       ``CountBetweenMarkers`` counts an input between the pixel markers
       for counting detectors.
   * - ``APDManager`` / ``PMTManager``
     - No separate mock *class* — the real manager generates synthetic
       scan-shaped samples in place.
     - Automatic whenever ``nidaqManager.isSimulated`` is true (i.e.
       ``nidaq.simulation: true``), or forced via
       ``"simulation_mode": true`` in ``managerProperties`` against real
       hardware.
     - Yes: in simulation each starts its own synthetic scan when the scan
       is built (see *NI-DAQ / scan simulation* below).

APD synthetic data is modeled as a monotonic cumulative counter that
reconstructs to bounded non-negative integer photon counts
(``mockPhotonCountMean``, ``mockPhotonCountMax``, ``mockRandomSeed``). With
``mockSample`` the mean follows a synthetic sample (cells and beads) at the
position the scan waveforms put the beam at each sample, so images follow the
scanners (``_mock_sample.py``; see :doc:`devices/detectors`). PMT
synthetic data is bounded ``float32`` voltage samples averaged per pixel
(``mockVoltageMin``/``mockVoltageMax``/``mockVoltageMean``/``mockVoltageNoiseStd``,
default range ``-5.0..5.0`` V).

A mock ``HamamatsuManager`` camera takes the same ``mockSample`` block for
MoNaLISA: each triggered frame shows a square foci lattice fixed on the camera
(``latticePeriodUm``, optional ``latticeAngleDeg``, ``spotSigmaUm``,
``peakCounts``, ``offsetCounts``), each focus as bright as the synthetic sample
under it, with the sample moved by the stage position the scan waveforms give
at that frame's camera TTL (``_mock_lattice.py``). A scan over one lattice
period therefore holds the whole sample. Only X and Y are scanned; Z and the
ON/OFF switching steps do not change the frames. The mock's
``timing_readout_time`` is in seconds and follows the ROI height (10 ms for the
full 2048 rows).

Positioners / stages
~~~~~~~~~~~~~~~~~~~~~

A stage that is not there is reported not connected and refuses moves with its
name; ``useMockOnFailure: true`` is the opt-in for a reported mock. The mocks
that exist:

* ``MockPositionerManager`` — a standalone one-axis manager (no serial/DAQ
  backing at all) used directly in setup JSON for repeat/timelapse-style
  mock stages. Correctly tracks position in ``self._position``.
* ``NidaqPositionerManager`` — runs against a simulated NI-DAQ
  (``nidaq.simulation: true``); no physical AO/DO channels are opened.
* ``MHXYStageManager`` (Marzhauser XY), ``PiezoconceptZManager`` /
  ``PiezoconceptZManager2`` and ``SQUIDStageManager``: a ``rs232device`` that
  cannot be looked up is an error naming it; with ``useMockOnFailure`` a
  ``MockRS232Driver`` stands in (for SQUID it carries a small mock board that
  accepts and logs moves). A serial port that fails to open is the transport's
  failure: the stage reports itself not connected (the Marzhauser stage by
  refusing to sync a position from a placeholder port) and reconnects with
  the port.
* ``KinesisStageManager``, ``PIStageManager`` and ``KDC101PositionerManager``:
  a ``MOCK_`` serial / port is a configured mock; a stage that fails to open
  is not connected (PI keeps its last known position and refuses moves), and a
  reconnect re-reads the position and moves nothing.
* ``GRBLStageManager``: no mock. After a reconnect the board's position is
  unknown: moves are refused until the user references the stage (the
  Positioner panel's Reference action homes the board).
* ``SmarACTPositionerManager`` — no mock. A missing MCSControl library makes
  the module unavailable, and a stage that is not found fails the manager's
  construction; either way the stage is left out and reported as an error.
* Rotators: ``KinesisRotatorManager``, ``StandaRotatorManager`` and
  ``ElliptecRotatorManager`` use a mock only for a ``MOCK_`` serial / port, or
  with ``useMockOnFailure: true``; otherwise they are not connected, refuse
  moves, and reconnect from Hardware status (the Elliptec bus re-reads every
  address once and never homes or moves).

Lasers
~~~~~~

There is no dedicated mock laser manager and no ``laser.simulation`` flag
analogous to ``nidaq.simulation`` (the Cobolt managers have their own
``simulation``). A laser that is not there is never a mock unless the setup
says so: it is reported not connected, its commands are refused with its name,
and a reconnect brings it back OFF (its cached setpoint is kept but not
applied, so a later power change cannot light it).

* ``Cobolt0601LaserManager`` (and its ``LantzLaserManager`` base),
  ``Cobolt0601NewLaserManager``, ``CoolLEDLaserManager``,
  ``ESP32LEDLaserManager`` and ``PyMicroscopeLaserManager``: absent by
  default; ``useMockOnFailure: true`` runs a reported mock. ``simulation:
  true`` (Cobolt) is a configured mock.
* ``PulseStreamerLaserManager``: ImSwitch2 never builds a
  ``pulseStreamerManager``, so this laser is reported as not available (use
  ``PulseGeneratorLaserManager``); a mock only with the opt-in.
* Lasers driven over RS232 depend on the RS232 manager they are bound to,
  which leaves a placeholder ``MockRS232Driver`` port if it cannot be opened
  so that they can still be built; a device on a failed transport is not
  usable (its refusal names the transport) and recovers when the transport
  reconnects.
* ``GRBLLaserManager`` is bound to a ``GRBLManager`` board, which has no mock:
  a port that cannot be opened leaves the board not connected and the laser
  refusing commands until the board is reconnected (then OFF).
* ``PulseGeneratorLaserManager`` (and any manager built against
  ``lowLevelManagers['pulseGeneratorManager']``) degrades to a no-op mock
  only when the setup has no pulse generator at all. When a Teensy is
  configured but its port cannot be opened (and ``useMockOnFailure`` is
  false) the Teensy is not connected and reported, the laser is still built,
  and its commands raise ``DeviceNotConnectedError`` until the Teensy is
  reconnected. A Teensy with no port, or with ``useMockOnFailure`` true, runs
  on the mock driver.

SLMs
~~~~

``HamamatsuSLMdviManager`` / ``HamamatsuSLMusbManager`` expose an explicit
``mockermode`` manager property. ``HamamatsuSLMusbManager`` whose DLL cannot
be loaded (or lacks the expected functions) is reported not connected:
``upload_pattern`` refuses with the SLM's name and the SLM panel's Connect
retries the DLL and the USB device (it never uploads by itself). With
``useMockOnFailure: true`` it switches to a reported mock instead. The DVI
manager mocks only when ``mockermode`` is set.

Flip mirrors / stands / serial
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* ``ThorlabsMFFMockManager`` (→ ``MockThorlabsMFFManager``) is a dedicated
  mock flip-mirror manager, selected explicitly via ``managerName`` rather
  than a hardware-failure fallback.
* ``LeicaDMIStandMockManager`` (→ ``MockLeicaDMIStandManager``) is the
  configured mock stand. The real ``LeicaDMIStandManager`` and
  ``LeicaDMIZPositionerManager`` have no mock: a stand whose serial port did
  not open is reported not connected and refuses commands by name.
* A stand manager class that cannot be loaded is reported as failed (a stand
  that does nothing stands in so stand controllers keep working); its
  ``<managerName>_mock`` twin is loaded only with ``useMockOnFailure: true``.
* ``MockRS232Driver`` is the placeholder serial driver ``RS232Manager``
  leaves in place when a port cannot be opened (so that devices on it can be
  built) and the opt-in driver of the stages above. It logs writes/queries and
  always returns ``None`` from ``read()`` (matching a real timeout), rather
  than modeling any device protocol; devices on it do not look connected.

NI-DAQ / scan simulation
~~~~~~~~~~~~~~~~~~~~~~~~~

``nidaq.simulation: true`` is the setup-level switch that puts scanning
itself into software-only mode
(``imswitch/imcontrol/model/managers/mockscan/``):

.. code-block:: python

   class SimulatedScanPlan:
       """Per-scan plan for software-only NI-DAQ simulation."""
       # nominal duration, scan position count, per-detector frame counts,
       # derived from setupInfo + the scan's signal/TTL dictionaries.

   class ScanSimulationCoordinator:
       """Owns software-only scan timing and virtual frame-trigger dispatch."""

``NidaqManager`` delegates to the coordinator instead of building real
AO/DO tasks. For each scan the coordinator builds a ``SimulatedScanPlan``
and runs it on a worker thread, which spreads every detector's planned frame
count over a wall-clock duration (the plan's duration, clamped to
0.2–5 s):

* The coordinator emits ``sigFrameTrigger(detectorName, n)`` as frames fall
  due; ``NidaqManager`` re-emits it as ``sigSimScanFrameTrigger``.
  ``HamamatsuManager`` connects to that signal when its camera is the mock
  and passes ``n`` on to the camera's ``mockTrigger(n)``, which queues
  exactly ``n`` frames. No other detector manager listens to it.
* ``APDManager`` and ``PMTManager`` do not use the frame triggers. In
  simulation mode they call their own ``mockStartScan()`` when the scan is
  built, which runs their scan worker on synthetic samples.
* When the plan has run, the worker emits ``sigDone``, which is connected to
  ``NidaqManager.scanDone()``. That completes the scan exactly once.

The managers' ``mockStopScan()`` and ``mockScanDone()`` methods are used
only by tests. This design replaced an earlier one where
``registerExternalScanDriver()`` globally suppressed camera triggering
whenever an APD/PMT was present, which broke mixed detector setups;
``registerExternalScanDriver()`` is now a no-op kept for compatibility.

Missing NI-DAQmx is not simulation
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

``nidaq.simulation: false`` means that the setup requests real NI-DAQ
operation. If the ``nidaqmx`` Python backend cannot be imported, ImControl no
longer aborts startup: the configured NI-DAQ infrastructure is reported as
unavailable and the rest of Hardware Control can continue to load. This is a
degraded real-hardware state, **not** an automatic mock fallback.

In that state, one-shot AO/DO writes report failure and an NI-DAQ scan is
refused before it arms. The scan simulator, virtual camera triggers and
synthetic APD/PMT scan data are enabled only by the explicit
``nidaq.simulation: true`` setting. This avoids producing plausible simulated
data when a real microscope merely lost its NI-DAQ dependency.

Workflow facade
~~~~~~~~~~~~~~~

``imswitch/imcontrol/model/workflows/mock_facade.py`` provides
``build_mock_facade()``: a ``MicroscopeFacade`` stand-in that records every
call (name, args, kwargs) and returns canned camera data, used by headless
workflow unit tests. This is a *test utility*, not a runtime setup-config
mock — it's instantiated directly in test code, not selected through a
setup JSON.

Plugin-repo device mocks
~~~~~~~~~~~~~~~~~~~~~~~~~

Out-of-tree device plugins invented their own conventions, neither of which
matches core:

* ``imswitch-device-thorlabs`` (ThorCam TSI): mock is selected by
  ``cameraSerial`` starting with ``MOCK_``.
* ``imswitch-zhinst-devices`` (lock-in demodulator): mock is selected by an
  explicit ``useMock`` / ``useMockOnFailure`` manager property, with
  ``mockAmplitude``/``mockFrequencyHz``/``mockNoiseStd``/``mockSeed`` tuning
  knobs.

See :doc:`devices/plugins` for the plugin authoring contract in general; it
does not yet prescribe a mock convention.

Setup templates
----------------

Ready-to-use hardware-free setup files, all under
``imswitch/_data/user_defaults/imcontrol_setups/``:

* ``simple_mock_setup.json`` — mock camera (``AVManager``) for live widefield and one simulated
  APD imaging the synthetic sample (``mockSample``) through the
  SimplePointScan panel; galvos reaching 100 µm, three gated lasers,
  ``nidaq.simulation: true``.
* ``galvo_apd_simple_mock_scan_setup.json`` — the same panel with two APDs
  and no camera, for the panel's reference-detector choice and its tests.
* ``simple_monalisa_mock_scan_setup.json`` — the SimpleMoNaLISA panel on a
  mock Hamamatsu camera (Live switches it to the internal trigger, an
  acquisition to the external frame trigger) whose frames show the synthetic
  sample under a 0.72 µm foci lattice (``mockSample``), so a recording
  reconstructs to cells and beads; simulated NI-DAQ axes and lasers.
* ``example_mock.json`` — minimal mock camera (``AVManager``) + mock XY
  stage, general-purpose GUI smoke setup.
* ``example_no_hardware.json`` — the baseline profile for
  :doc:`no-hardware-validation`; no lasers, simulated NI-DAQ, all physical
  I/O channels ``null``.
* ``mock_scan_setup.json`` — pure software MoNaLISA/live-reconstruction
  setup: mock camera, mock positioners, no physical AO/DO channels,
  ``nidaq.simulation: true``.
* ``hamamatsu_mock_scan_setup.json`` — scan setup with a trigger-aware
  ``HamamatsuManager`` mock camera in external frame-trigger mode; the
  simulation coordinator drives its virtual camera triggers.
* ``mixed_hamamatsu_apd_mock_scan_setup.json`` — trigger-gated mock
  Hamamatsu camera *and* synthetic APD scan data in the same setup, the
  regression case for the mixed-detector race fixed in the scan simulation
  coordinator work.
* ``galvo_apd_mock_scan_setup.json`` — an APD with ``NidaqPositionerManager``
  galvo/piezo axes and ``NidaqLaserManager`` lasers on a simulated NI-DAQ,
  for designing, running and recording Advanced (galvo-designer) scans,
  including single-axis scans.
* ``galvo_flim_mock_scan_setup.json`` — the same, plus a simulated Swabian
  Time Tagger (``timeTagger.simulation``) and a ``SwabianTimeTaggerManager``
  FLIM detector on it: a lifetime scan runs, fits and records end to end
  with no hardware, imaging two bead populations of 1.5 ns and 4.0 ns.
* ``galvo_two_apd_counting_mock_setup.json`` — two single-photon detectors on
  one simulated Time Tagger, each counting photons per pixel (no laser sync,
  no FLIM): one scan, two images, one card.
* ``galvo_two_colour_flim_mock_setup.json`` — two FLIM detectors on one
  simulated Time Tagger against one laser sync.

Treat "null AO/DO channels" (no physical scan output built) and "fake
``Dev1/...`` detector input names" (manager configuration placeholders only,
required by ``APDManager``/etc. field validation) as two distinct kinds of
"fake". The ``__comment__`` entry at the top of each scan setup file
describes what that file fakes.

Limitations
------------

These are current, real gaps — not aspirational — as of 2026-09-25:

* **No unified mock contract.** Enablement conventions differ per family:
  ``cameraListIndex: "mock"`` (cameras), automatic try/except fallback
  (rotators, stands, some lasers/stages), an explicit ``mockermode``
  property (SLM), a ``MOCK_``-prefixed serial string (ThorCam TSI plugin),
  and a ``useMock`` property (zhinst plugin). Nothing declares "is this
  manager mockable and how" in one discoverable place.
* **ScanLapse (timelapse) has no stable in-suite regression through the real
  ``RecordingManager``/``WriterThread``.** A standalone two-cycle Hamamatsu
  ScanLapse reproduction completes cleanly, but the pytest version reliably
  aborts during teardown (writer thread blocked on its queue while the main
  thread waits in ``RecordingManager.endRecording()``) — a Qt/pytest
  lifecycle issue, not a trigger-delivery or cycling-logic bug. Every such
  test was written, hit this, and was removed rather than left flaky; the
  root cause (real ``threading.Thread`` writer teardown vs. pytest's Qt event
  loop) is still undiagnosed. What *is* now covered:
  ``test_scanlapse_two_cycle_drain_and_progression`` drives the controller's
  two-cycle lapse state machine (``nextLapse``/``scanDone``/
  ``recordingCycleEnded``, drain-retry, per-cycle savename/``recLapseIndex``,
  final-cycle teardown) against a fake ``RecordingManager`` with no real
  ``QThread``/``WriterThread`` involved, so it can't hit the teardown abort.
  It locks down the cycling contract; it does not exercise real HDF5/writer
  finalization across cycles.
* **Aborting does not stop a running scan, real or mock.** The NI-DAQ scan
  controllers share ``abortScan()`` from ``SuperScanController``; it
  cancels pending repeat, sequence and follow-up runs, but a scan already
  running continues to its full programmed length and the run ends on the
  NI-DAQ's own ``sigScanDone``. This isn't mock-specific: real NI-DAQ AO/DO
  waveform tasks aren't interrupted early either, by the same design. The
  mock side is already ready for this if it's ever added:
  ``ScanSimulationCoordinator.stop()`` → ``SimulatedScanWorker.stop()`` sets
  a flag checked once per ~30 ms tick, so an external call aborts within one
  tick (measured ~17 ms), not the 5 s duration cap, and correctly suppresses
  ``sigDone`` when aborted mid-run. (An earlier version of this page claimed
  the opposite — that abort only unblocks after the capped duration timer —
  based on a stale note written before this coordinator existed; verified
  against the current code and corrected here.)
* **Synthetic detector content isn't a "fake specimen."** APD/PMT and camera
  mock data is bounded noise tuned by mean/max/seed knobs, not derived from
  a simulated sample. It's enough to validate frame counts, dtypes, and
  timing contracts, but it won't exercise reconstruction/segmentation logic
  meaningfully (e.g. BeadRec, live-reconstruction) beyond "did a frame
  arrive."
* **No SLM/rotator simulation of optical effect.** ``mockermode`` and the
  rotator mocks accept commands and hold state, but there's no simulated
  beam/polarization/phase effect behind them.
* **Plugin mock conventions aren't documented as a contract**, so each new
  out-of-tree device plugin is likely to invent a third convention.

Future work
------------

Roughly in priority order:

1. **Diagnose the real-writer-thread ScanLapse pytest teardown abort.** The
   controller-level cycling contract now has coverage (see Limitations); what
   remains is the actual ``WriterThread``/``QThread`` teardown across two
   real recording cycles under pytest. Candidate next step: run the
   writer-thread-wait outside the Qt event loop under test, or add an
   explicit test-only drain/timeout, rather than another retry of the same
   full end-to-end test shape that has aborted every previous time.
2. **Make aborting stop a running scan** (real and mock). This is a
   general scan-lifecycle feature, not mock-only work — see Limitations.
   When it lands, wire it to
   ``NidaqManager``/``ScanSimulationCoordinator.stop()`` for the simulated
   path; no coordinator-side change is needed first, it already aborts
   promptly.
3. **Define one mock-manager contract/property** (e.g. a documented
   ``managerProperties["mock"]`` convention plus a small
   ``MockCapableManager`` mixin/protocol) that every device family — cameras,
   positioners, lasers, rotators, SLMs, stands — is expected to follow, and
   retrofit the existing ad hoc conventions onto it over time. Document it
   in :doc:`adding-device-support` and :doc:`devices/plugins` so new
   in-tree and plugin managers pick a single pattern instead of inventing
   another one.
4. *(dropped by decision, 2026-07-02)* ~~Give the live-reconstruction debug
   loop a synthetic sample.~~ Judged overkill: replaying *real* legacy
   recordings through the real storers/live sources (a local harness, not
   in-repo) validates the streaming
   pipeline end-to-end with data whose reconstruction can actually be
   judged, which covers the need better than a simulated scene would.
5. **Add SLM/rotator optical-effect stubs** where cheap (e.g. rotator mock
   angle affecting a reported polarization value) so downstream logic that
   reacts to those readings has something non-trivial to see in no-hardware
   tests.
6. **Document the plugin mock convention** once (3) exists, and align the
   ThorCam-TSI (``MOCK_`` prefix) and zhinst (``useMock``) plugin examples
   with it as the reference implementation for third-party device authors.

Related documentation
-----------------------

* :doc:`no-hardware-validation` — the test policy and CI command that this
  infrastructure supports.
* :doc:`adding-device-support` — manager authoring guide, including the
  pulse-generator mock-mode fallback pattern.
* :doc:`devices/plugins` — plugin device contract.
* :doc:`current-state-and-known-issues` — broader project status.
