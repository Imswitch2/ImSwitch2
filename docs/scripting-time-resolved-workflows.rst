**********************************************
Time-Resolved Detector Workflows (Cookbook)
**********************************************

Overview
========

This cookbook describes the **general pattern for detector-side
time-resolved products** from photon-counting scans in ImSwitch2, using
the Swabian TimeTagger backend as the worked example throughout. The
pattern splits into three layers, each usable on its own:

* a **generic detector contract** any TCSPC/time-gating backend can
  implement (``imswitch/imcontrol/model/timeresolved/``);
* **opt-in, headless workflows** built only on that contract
  (``imswitch/imcontrol/model/workflows/time_resolved.py``):

  - binned photon-arrival histograms per scan pixel,
  - software time-gated STED images,
  - tau-STED / FLIM-STED lifetime products;

* a **workflow facade entry** that scripts use to reach both
  (``api.imcontrol.buildWorkflowFacade(...)``).

Because the workflows talk to the contract rather than to a
Swabian-specific API, another time tagger (or any photon-counting
detector that can bin arrival times) plugs into the same workflows by
implementing the same contract — see `Adding a new backend`_.

The normal FLIM live view and recording path stay unchanged. The
advanced products are written through an explicit side channel only when
a script or workflow asks for them.

The detector contract
=====================

The contract lives in
``imswitch/imcontrol/model/timeresolved/detector_contract.py`` as
``TimeResolvedDetectorMixin``. A backend detector manager implements
five methods:

``timeResolvedCapabilities() -> dict``
    Advertises what the backend can do (which products, axis support).

``configureTimeResolvedProducts(config: TimeResolvedScanConfig) -> None``
    Arms product capture for the next scan (gates, optional cube
    capture, optional lifetime fit).

``waitForFinalTimeResolvedProducts(timeout_s) -> TimeResolvedScanProducts``
    Blocks until the products for the completed scan are ready.

``getLastTimeResolvedProducts(copy=True) -> TimeResolvedScanProducts | None``
    Returns the most recent products without waiting.

``clearTimeResolvedProducts() -> None``
    Drops any held products.

The shared types come from
``imswitch/imcontrol/model/timeresolved/types.py``:

* ``TimeResolvedScanConfig`` — what to capture (gates, cube, fit);
* ``TimeResolvedScanProducts`` — what came back (time axis, decay,
  intensity, optional per-pixel cube, gate images, lifetime products);
* ``GateSpec`` — a named ``start_ns <= t < stop_ns`` gate interval;
* ``LifetimeFitConfig`` — fit method and thresholds for lifetime
  estimation.

Backend-agnostic math (decay aggregation, intensity from cube, gate
image computation) is shared in
``imswitch/imcontrol/model/timeresolved/processing.py``, so a new
backend only supplies raw binned data.

The facade entry
================

Time-resolved workflows need a facade with a ``time_resolved`` detector.
When scripts are run from the ImSwitch2 Scripting widget,
``api.imcontrol.buildWorkflowFacade(...)`` also attaches ``facade.scan``;
the workflow can then trigger the currently configured ScanWidget scan
and wait for completion.

.. code-block:: python

   facade = api.imcontrol.buildWorkflowFacade(
       time_resolved_detector_name="FLIM",
   )

``time_resolved_detector_name``
    Name of a detector entry whose manager implements the time-resolved
    contract. For Swabian setups this is often ``"FLIM"``. The facade
    wraps the manager in a ``TimeResolvedDetectorFacade`` exposing
    ``configure(config)``, ``wait_for_final(timeout_s)``,
    ``get_last(copy=True)``, ``clear()`` and ``capabilities()``; a
    detector that misses part of the contract is rejected with a clear
    ``TypeError`` naming the missing methods.

``time_resolved_detector_names``
    Several such detectors, e.g. ``["FLIM_green", "FLIM_red"]`` (two FLIM
    detectors on one Time Tagger, each on its own photon input). They are
    exposed by name in ``facade.time_resolved_detectors``;
    ``facade.time_resolved`` is the first. The workflows below then run on
    all of them in **one** scan (see *Several detectors in one scan*).
    ``time_resolved_detector_name`` keeps working and comes first when both
    are given.

``facade.scan.run_once()``
    Triggers one scan with the existing ScanWidget configuration and, by
    default, waits until that scan has ended: a coordinated Scan
    controller reports the end of exactly this request, and a refused or
    failed scan raises. A blocking ``run_once()`` refuses to run on the
    GUI thread, and needs exactly one scan source that can report such an
    exact completion; otherwise pass ``wait=False``. The time-resolved
    workflows call this automatically when no explicit acquisition
    callable is passed.

The workflows
=============

All three workflows share one base (``TimeResolvedScanWorkflow``) whose
``run()`` does: configure the detector → run the acquisition → wait for
final products → save. The acquisition step is deliberately just a
no-argument callable: by default the workflow uses
``facade.scan.run_once()``, but a script can pass any callable (its own
scan sequence, an external trigger) without coupling the workflow to one
scanner implementation.

Each workflow takes a parameters dataclass and returns a
``TimeResolvedWorkflowResult``: ``products`` (the
``TimeResolvedScanProducts``), ``save_folder`` and ``output_paths``
(one path per written artifact, keyed by label) of the first detector, and
for every detector ``products_by_detector``, ``output_paths_by_detector``
and ``errors_by_detector``, with the run's ``run_id``.

Several detectors in one scan
-----------------------------

With several time-resolved detectors on the facade
(``time_resolved_detector_names=[...]``) a run:

1. leases every detector (each stays armed until its final frame is in);
2. opens a product session on each, with its own owner token. If any is
   refused -- a script or the Lifetime panel owns that detector's session
   -- the sessions opened so far are cleared, so none stays armed, and the
   error names the detector;
3. runs the scan **once**;
4. collects each detector's final products (the scan's ``timeout_s`` is
   one deadline for all of them);
5. clears every session in a ``finally``; one clear that raises does not
   keep the others armed (the run then raises, naming it);
6. saves one set of files per detector (see *Output files*).

**Partial failure.** A detector whose final frame times out or fails is
reported in ``result.errors_by_detector``; the others are still returned
and saved. The run raises only when *every* detector failed -- or, with
``params.strict=True``, when any did (after saving the others). A final
frame that came back *invalid* (overflows, a frame the card never closed)
is a result, saved and flagged ``frame_valid`` False as with one detector;
``result.invalid_detectors`` lists them. With a single detector nothing
changes: a timeout raises as before.

**Per-detector settings.** Each detector measures with its own binwidth,
``t0`` and number of bins; gates given relative to the peak
(``reference="peak"``) resolve against *each detector's own* IRF peak,
and the file records both the configured and the resolved bounds. The fit
configuration (``params.fit``) applies to all of them unless
``params.fit_by_detector`` gives a detector its own (the Lifetime panel
does: every detector keeps its own method, threshold and rep rate).
``fit.laser_rep_rate_mhz=None`` (the default) leaves each detector's rep
rate as configured.

.. code-block:: python

   facade = api.imcontrol.buildWorkflowFacade(
       time_resolved_detector_names=["FLIM_green", "FLIM_red"])
   result = BinnedPhotonArrivalWorkflow(facade, BinnedPhotonArrivalParams(
       save_folder=api.imcontrol.getRecFolder())).run()
   for name, products in result.products_by_detector.items():
       print(name, products.cube_counts.shape, result.output_paths_by_detector[name]["h5"])

Worked example: binned photon arrivals
======================================

Use ``BinnedPhotonArrivalWorkflow`` when you need the full per-pixel
TCSPC cube. The saved cube has axes ``("y", "x", "tcspc_bin")`` for
the current Swabian implementation.

.. code-block:: python

   from imswitch.imcontrol.model.workflows import (
       BinnedPhotonArrivalParams,
       BinnedPhotonArrivalWorkflow,
       GateSpec,
   )

   facade = api.imcontrol.buildWorkflowFacade(
       time_resolved_detector_name="FLIM",
   )

   params = BinnedPhotonArrivalParams(
       gates=(
           GateSpec("early", 0.5, 2.5),
           GateSpec("late", 2.5, 8.0),
       ),
       timeout_s=120.0,
       measurements_root="D:/Measurements",
       save_h5=True,
       save_tiff=True,
   )

   result = BinnedPhotonArrivalWorkflow(facade, params).run()
   print(result.output_paths["h5"])

Worked example: time-gated STED
===============================

Use ``GatedSTEDWorkflow`` to compute one image per software time gate.
The STED excitation/depletion timing remains controlled by the current
scan and TTL setup; the workflow only gates photon arrival times after
acquisition.

Gate intervals are interpreted as ``start_ns <= t < stop_ns``.

.. code-block:: python

   from imswitch.imcontrol.model.workflows import (
       GateSpec,
       GatedSTEDParams,
       GatedSTEDWorkflow,
   )

   facade = api.imcontrol.buildWorkflowFacade(
       time_resolved_detector_name="FLIM",
   )

   params = GatedSTEDParams(
       gates=(
           GateSpec("early", 0.5, 2.5),
           GateSpec("late", 2.5, 8.0),
       ),
       capture_cube=False,
       timeout_s=120.0,
       measurements_root="D:/Measurements",
   )

   result = GatedSTEDWorkflow(facade, params).run()
   late_image = result.products.gate_images["late"]

Worked example: tau-STED / FLIM-STED
====================================

Use ``TauSTEDWorkflow`` when the desired product is a lifetime image,
global decay, and global tau fit for a STED scan.

.. code-block:: python

   from imswitch.imcontrol.model.workflows import (
       LifetimeFitConfig,
       TauSTEDParams,
       TauSTEDWorkflow,
   )

   facade = api.imcontrol.buildWorkflowFacade(
       time_resolved_detector_name="FLIM",
   )

   params = TauSTEDParams(
       fit=LifetimeFitConfig(
           method="moment",
           min_counts_per_pixel=20,
           laser_rep_rate_mhz=80.0,
       ),
       capture_cube=False,
       timeout_s=120.0,
       measurements_root="D:/Measurements",
   )

   result = TauSTEDWorkflow(facade, params).run()
   tau_ns = result.products.global_tau_ns

Output files
============

Workflow output is written under ``measurements_root/YYYY_MM_DD`` unless
``save_folder`` is provided (the tutorials pass the Recording widget's
folder, ``api.imcontrol.getRecFolder()``). The writers live in
``imswitch.imcontrol.model.timeresolved.io`` and are the ones the Lifetime
widget's Save uses, so a script and the panel write identical files. HDF5
output uses this schema (format version 2):

.. code-block:: text

   <measurement>_<HHMMSS>.h5                one detector
   <measurement>_<detector>_<HHMMSS>.h5     each detector of a run of several
     attrs/
       created_unix_s, workflow_name, backend, detector_name
       format_version          2
       metadata_json           with "run" (below)
       run_id
       tcspc_direction, frames_accumulated, overflows, pileup_max,
       background_rate_hz
     scan/
       attrs/metadata_json
     time_resolved/
       t_axis_ns
       decay_counts
       intensity
       lifetime_ns        optional
       cube_counts        optional; the card's integer counts, gzip
     gates/
       <gate_name>
         attrs/start_ns, stop_ns, reference        as configured
         attrs/resolved_start_ns, resolved_stop_ns  on the histogram axis
     fit/
       attrs/method, min_counts_per_pixel, laser_rep_rate_mhz,
             peak_bin, peak_time_ns, global_tau_ns
     time_tagger/
       attrs/metadata_json (model, serial, roles, conditioning, direction)
       attrs/model, serial, is_mock, tcspc_direction, conditioned
     background/
       attrs/rate_hz, per_bin
     irf/                 optional
       t_axis_ns, counts; attrs/peak_ns, fwhm_ns

**File names and the run id.** A run of one detector writes
``<measurement>_<HHMMSS>.h5`` (and ``..._intensity.tif`` and so on), as
before. A run of several writes one set per detector, the detector's name
in each file name and the *same* time stamp in all of them:
``two_cubes_FLIM_green_140404.h5`` and ``two_cubes_FLIM_red_140404.h5``.
Every file of a run carries ``run`` in its ``metadata_json`` --
``run_id`` (shared by the set, also the plain attr ``run_id``),
``detector`` (this file's), ``detectors`` (all detectors of the run,
failed ones included) and ``files`` (the loadable file of each detector,
by name) -- so the set can be found again from any one of its files:
``load_run(path)`` returns ``{detector: products}`` for the whole run (a
file without a run, older or written by ``save_products``, comes back
alone). ``load_products(path)`` is unchanged. ``save_run_products`` is the
writer, shared by the workflows and the Lifetime panel's Save.

``save_tiff=True`` additionally writes preview TIFFs for intensity,
lifetime, and each gate image. ``save_npz=True`` writes a compressed
NumPy archive useful for quick script-side inspection.
``load_products(path)`` reads an HDF5 or NPZ file (version 1 or 2) back
into a ``TimeResolvedScanProducts``; the gates' saved bounds land in
``metadata["gates"]``. Gate presets (``load_gate_preset`` /
``save_gate_preset``) are the JSON files under
``tutorial/timetagger/gate_presets`` that tutorial 12 and the Lifetime
widget share: a top-level ``reference`` (``"peak"`` for gates measured
from the IRF peak), the gates, and an optional ``ratio`` pair.

``TimeResolvedScanProducts`` version 2 adds ``tcspc_direction``,
``background_rate_hz``, ``pileup_max``, ``overflows``,
``frames_accumulated``, an optional ``irf`` and ``format_version``, all
with defaults so older producers still construct it.

Adding a new backend
====================

To make another photon-counting detector drive these workflows
unchanged:

1. Implement the five ``TimeResolvedDetectorMixin`` methods on your
   detector manager, returning the shared
   ``TimeResolvedScanProducts`` type.
2. Report honest ``timeResolvedCapabilities()`` and raise a clear error
   from ``configureTimeResolvedProducts`` for scan shapes you do not
   support, rather than mislabeling axes.
3. Reuse the helpers in
   ``imswitch/imcontrol/model/timeresolved/processing.py`` for decay
   aggregation, intensity and gate images — your backend only needs to
   produce binned arrival data.
4. Add a mock mode so the workflows are testable without hardware, then
   run the workflow unit tests under ``imswitch/imcontrol/_test/unit/``.

See ``SwabianTimeTaggerManager`` in
``imswitch/imcontrol/model/managers/detectors/SwabianTimeTaggerManager.py``
as the complete worked example of the contract implementation.

Backend limits (worked example)
===============================

The Swabian implementation currently supports explicit time-resolved
workflow products for 2D ``x/y`` scans. If product capture is enabled
and the scan has an active outer axis such as ``z`` or time, the manager
raises a clear error instead of silently mislabeling dimensions.

Example scripts
===============

The three workflows are tutorials, run on the simulated card and kept
working by the shipped-tutorial test, under
``imswitch/_data/user_defaults/scripts/tutorial/timetagger/``:

* ``11_binned_photon_arrivals.py`` -- the cube and gates saved, read back
  with ``load_products``
* ``12_gated_sted.py`` -- gates from a peak-relative preset, the
  late/early ratio, the STED pulse marker
* ``13_tau_sted.py`` -- the per-pixel lifetime image and the version-2
  product fields
* ``15_two_detectors_one_scan.py`` -- two FLIM detectors, one scan, both
  cubes saved with a common run id and read back with ``load_run``

Related documentation
=====================

* :doc:`scripting-wfs-workflows` — the general workflow-scripting
  cookbook (parameters dataclasses, facade pattern, composition,
  headless testing) with WidefieldSTARSS as the worked example.
* :doc:`scripting` — the scripting module and ``api.imcontrol`` surface.
* Design plan:
  ``docs/design/plans/time-resolved-detector-workflows.md``.
