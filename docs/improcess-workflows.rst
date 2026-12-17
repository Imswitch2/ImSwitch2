*******************
ImProcess workflows
*******************

Overview
========

An ImProcess **workflow** reconstructs and processes data without the GUI:
a batch of recordings through the same reconstructor and the same
processing steps, from a terminal, a scheduled job, or any Python
process, including an ImScripting script (:doc:`scripting`). The GUI runs
the same workflow files (see :ref:`workflows-replay`). To go from a recording
to a saved result step by step, start with :ref:`workflows-walkthrough`.

A workflow is an ordered list of **steps**:

* ``Source`` — a recording (a file and the dataset inside it);
* ``Reconstruct`` — one reconstructor over one source;
* ``Consolidate`` — several reconstructions merged into one;
* ``Process`` — a processor over one or more earlier results;
* ``Save`` — write one result.

Steps refer to earlier steps by id, or by ``id.port`` when a step has
several outputs (a channel split has one port per channel, a background
subtraction can have ``signal`` and ``background``). That is what lets a
workflow be a graph rather than a chain: a split, two differently-treated
branches, and a merge.

Every step runs through the code path the GUI uses — the same run
envelope for reconstructions, the same processor runner, the same staged
save protocol — so a result made by a workflow carries the same
**provenance graph**, on the same ports, with the same save receipts, as
one made by clicking. That is also what makes replay (:ref:`workflows-replay`)
possible.

Quick start
===========

.. code-block:: python

   from imswitch.improcess.workflows import (
       Workflow, Source, Reconstruct, Process, Save, bootstrap_registry, run,
   )

   wf = Workflow("project-and-blur", [
       Source("raw", path="scan.h5"),
       Reconstruct("rec", "view-only", inputs=["raw"]),
       Process("proj", "projection", {"axis": "C", "mode": "max"}, inputs=["rec"]),
       Process("blur", "filter", {"method": "gaussian", "radius": 1.5}, inputs=["proj"]),
       Save("out", input="blur", fmt="tiff"),
   ])

   with run(wf, registry=bootstrap_registry(), out_dir="results") as report:
       print(report.receipts[0].files)      # every file the save produced
       blurred = report.result("blur")      # the in-memory result, if you want it

The same workflow as a file, run from the terminal:

.. code-block:: yaml

   name: project-and-blur
   schema: 1
   steps:
     - {step: source, id: raw}
     - {step: reconstruct, id: rec, reconstructor: view-only, inputs: [raw]}
     - {step: process, id: proj, processor: projection, params: {axis: C, mode: max}, inputs: [rec]}
     - {step: process, id: blur, processor: filter, params: {method: gaussian, radius: 1.5}, inputs: [proj]}
     - {step: save, id: out, input: blur, fmt: tiff}

.. code-block:: bash

   python -m imswitch.improcess.workflows validate project.yaml
   python -m imswitch.improcess.workflows run project.yaml --input recordings/*.h5 --out results/

Worked examples live in ``examples/improcess_workflows/``; two of them run
on synthetic data with no arguments.

.. _workflows-walkthrough:

A walkthrough: from a recording to a saved result
=================================================

This is the path from a recording to a saved result in six steps. Each step
is: what you want, the few lines of YAML, the command, what you get. Do them
in order on your own data. The file names (``cell.h5``, ``lapse.h5``) stand
for your recordings. The commands run from the folder that holds them, and
every block here is run by the test suite on synthetic data
(``examples/improcess_workflows/walkthrough.py`` does the same from Python).

Step 1: one reconstruction and one processing step, saved
---------------------------------------------------------

*You want:* the image of a recording, blurred a little, saved.

.. walkthrough: file=blur.yaml

.. code-block:: yaml

   name: walkthrough-blur
   schema: 1
   steps:
     - {step: source, id: raw}
     - {step: reconstruct, id: rec, reconstructor: view-only, inputs: [raw]}
     - {step: process, id: blur, processor: filter, params: {method: gaussian, radius: 1.5}, inputs: [rec]}
     - {step: save, id: out, input: blur, fmt: tiff}

The source has no file name. The command gives it one. ``view-only`` shows
the recording as an image. ``filter`` blurs it. Which plugins exist, and
their settings, is printed by ``python -m imswitch.improcess.workflows list``.

.. walkthrough: command

.. code-block:: bash

   python -m imswitch.improcess.workflows validate blur.yaml
   python -m imswitch.improcess.workflows run blur.yaml --input cell.h5 --out results/

``validate`` checks the file before anything runs. ``run`` makes one result
per ``--input``.

*You get:*

.. walkthrough: output

.. code-block:: text

   walkthrough-blur: OK (4 steps)
   [0] ok  results/cell_out.ome.tif

``results/cell_out.ome.tif`` is the blurred image, an OME-TIFF. A summary CSV
sits beside it.

More: :ref:`workflows-anatomy`.

Step 2: chain a second reconstruction onto the first
----------------------------------------------------

*You want:* the result of one reconstruction to feed another. A light-sheet
recording is first deskewed (SNOUTY), and the deskewed volume is then
reconstructed with MoNaLISA.

The rule is one sentence: **a reconstructor takes any image result as its
input, except the few that read their recording file** (tiling, time-lapse,
polarisation map, WidefieldSTARSS), which take a source only.

This is the file you would write for a real recording. It is **illustration
only**: it does not run on the synthetic recording below. MoNaLISA reads the
scan layout and the lattice from what ImControl wrote into the recording.

.. walkthrough: illustration

.. code-block:: yaml

   name: walkthrough-chain-real
   schema: 1
   steps:
     - {step: source, id: raw}
     - step: reconstruct
       id: deskew
       reconstructor: snouty
       params: {device: CPU, alpha_deg: 30.0, sample_vx_size: 200.0}
       inputs: [raw]
     - step: reconstruct
       id: mona
       reconstructor: monalisa
       params: {device: CPU, preset: Fast}
       inputs: [deskew]
     - {step: save, id: out, input: mona, fmt: tiff}

This is the **runnable** version. It is the same chain with the scan layout
and the lattice written out, so that it runs on a synthetic recording that has
none. Use it to try the commands. On a real recording, use the file above.

.. walkthrough: file=chain.yaml

.. code-block:: yaml

   name: walkthrough-chain
   schema: 1
   steps:
     - {step: source, id: raw}
     - step: reconstruct
       id: deskew
       reconstructor: snouty
       params: {device: CPU, c_px: 100.0, alpha_deg: 30.0, dy: 210.0, sample_vx_size: 200.0, camera_offset: 100.0}
       inputs: [raw]
     - step: reconstruct
       id: mona
       reconstructor: monalisa
       params:
         device: CPU
         preset: Fast
         localization_mode: Manual
         manual_offset_x_px: 3.0
         manual_offset_y_px: 3.0
         manual_period_x_px: 8.0
         manual_period_y_px: 8.0
         scan_params:
           dimensions: [Up/Down, Right/Left, Back/Forth, Timepoints]
           directions: [pos, pos, pos]
           steps: ['4', '4', '1', '1']
           step_sizes: ['35', '35', '35', '1']
           n_linesteps: 1
           unidirectional: true
       inputs: [deskew]
     - {step: save, id: out, input: mona, fmt: tiff}

.. walkthrough: command

.. code-block:: bash

   python -m imswitch.improcess.workflows validate chain.yaml
   python -m imswitch.improcess.workflows run chain.yaml --input lapse.h5 --out results/

*You get:* ``results/lapse_out.ome.tif``, the MoNaLISA result. Its provenance
holds both reconstructions, in order.

More: :ref:`workflows-chaining`.

Step 3: the same thing on every timepoint
-----------------------------------------

*You want:* the chain of step 2 on a recording with many timepoints.

Write nothing more. If the recording has a T axis, SNOUTY and MoNaLISA each
run once per timepoint, and the results are stacked with T in front. This is
called auto-indexing. Run the same file on a two-timepoint recording:

.. walkthrough: command

.. code-block:: bash

   python -m imswitch.improcess.workflows run chain.yaml --input lapse_t.h5 --out results-t/

*You get:* ``results-t/lapse_t_out.ome.tif``, with its T axis. The provenance
records the loop once per step, and ``show-provenance`` prints it:

.. walkthrough: command

.. code-block:: bash

   python -m imswitch.improcess.workflows show-provenance results-t/lapse_t_out.ome.tif

.. walkthrough: output

.. code-block:: text

   …  reconstruct  snouty                   <- …  [looped over T=2]
   …  reconstruct  monalisa                 <- …  [looped over T=2]

(``…`` stands for the node ids, which differ from run to run, and for the
parameters printed under each line.) Each step ran once per timepoint and is
recorded once: ``[looped over T=2]``.

Two cases need a word in the file. Several steps for each timepoint, with only
the end kept: wrap them in a ``map``. A timepoint that needs what the one
before made: use a ``fold``.

More: :ref:`workflows-loops`, with the table :ref:`workflows-which-loop` that
says which one to take.

Step 4: change a value without editing the file
-----------------------------------------------

*You want:* a different blur radius for one run.

Name the value once, as a **control**, and set it on the command line. The
file is step 1's, with two more lines and ``schema: 2``:

.. walkthrough: file=blur_controls.yaml

.. code-block:: yaml

   name: walkthrough-blur
   schema: 2
   controls:
     - {name: radius, targets: [blur.radius]}
   steps:
     - {step: source, id: raw}
     - {step: reconstruct, id: rec, reconstructor: view-only, inputs: [raw]}
     - {step: process, id: blur, processor: filter, params: {method: gaussian, radius: 1.5}, inputs: [rec]}
     - {step: save, id: out, input: blur, fmt: tiff}

.. walkthrough: command

.. code-block:: bash

   python -m imswitch.improcess.workflows run blur_controls.yaml --input cell.h5 --out results-r3/ --set radius=3

For a value that differs from file to file, give the manifest a column with
the control's name. An empty cell keeps the value of ``--set``, or the file's:

.. walkthrough: file=runs.csv

.. code-block:: text

   raw,radius
   cell.h5,2.5
   cell_b.h5,

.. walkthrough: command

.. code-block:: bash

   python -m imswitch.improcess.workflows run blur_controls.yaml --manifest runs.csv --out results-runs/

*You get:* ``cell.h5`` blurred with radius 2.5 and ``cell_b.h5`` with 1.5.
Each saved file records the radius it was made with. The workflow file is
not changed.

More: :ref:`workflows-controls`.

Step 5: what is in the file you saved
-------------------------------------

A saved result holds three things:

* the **data**, with its axes and scales;
* **every step** that made it, with its parameters and the plugin versions
  (the *provenance*);
* the **complete metadata of the original recording**: laser powers, scan
  step sizes, everything ImControl wrote.

The recording can be moved or deleted. The result still knows how it was
made. Read it back:

.. walkthrough: python

.. code-block:: python

   from imswitch.improcess.model.provenance import source_metadata
   from imswitch.improcess.model.provenance_io import read_provenance

   recordings = source_metadata(read_provenance("results/lapse_out.ome.tif")).values()
   original = max(recordings, key=lambda entry: len(entry.get("via", [])))
   print(original["path"])
   print(original["attrs"]["Laser:488:Value"], original["attrs"]["ScanStage:axis_step_size"].tolist())

.. walkthrough: python-output

.. code-block:: text

   lapse.h5
   12.5 [0.05, 0.05, 0.5]

``source_metadata`` gives one entry per recording. When a result was made from
a file that was itself saved by ImProcess, that saved file is listed too. The
original recording is the entry with the longest ``via`` list, which names the
saved files between it and the result. An entry without ``via`` was read
directly. The line above takes the longest. A result made from two recordings
has two originals. Pick them by ``path``.

In ImProcess, select the result and open the Metadata panel: **Provenance →
Recording metadata** lists the same attributes.

More: :ref:`improcess-saved-result-contents`.

Step 6: get the workflow back from a result
-------------------------------------------

*You want:* the workflow that made a file, to run again or to change.

Every saved file carries its steps, so you do not need the YAML you wrote.
``replay`` turns them back into a workflow file. With ``--run`` it makes the
result again from the original recording and checks that the recording has not
changed:

.. walkthrough: command

.. code-block:: bash

   python -m imswitch.improcess.workflows replay results/lapse_out.ome.tif --out-workflow lapse_again.yaml
   python -m imswitch.improcess.workflows replay results/lapse_out.ome.tif --run --out replayed/

*You get:* ``lapse_again.yaml``, a workflow with the same steps and
parameters, and in ``replayed/`` a second copy of the result. In the GUI,
**Workflows → Export workflow of current result…** does the same for a result
in the list.

More: :ref:`workflows-replay`.

.. _workflows-anatomy:

Anatomy of a workflow
=====================

Steps and references
--------------------

.. list-table::
   :header-rows: 1
   :widths: 16 44 40

   * - Step
     - Fields
     - Ports it produces
   * - ``Source``
     - ``id``; ``path`` (optional until bound), ``dataset`` (needed when the container holds several), ``source_kind`` (``auto`` / ``image`` / ``tiling-manifest``), ``fingerprint`` (recorded by replay)
     - ``data``
   * - ``Reconstruct``
     - ``id``, ``reconstructor`` (plugin id), ``params``, ``inputs`` (exactly one: a source, or any step that produces an image)
     - ``out``
   * - ``Consolidate``
     - ``id``, ``reconstructor``, ``inputs`` (reconstructions by that reconstructor); no ``params`` — consolidation merges what the reconstructions already are
     - ``out``
   * - ``Process``
     - ``id``, ``processor`` (plugin id), ``params``, ``inputs`` (ordered), ``restriction`` (optional ROI restriction in the form the provenance records it; the run is narrowed to those regions, as the GUI's "apply within ROI" does)
     - what the processor declares (see below)
   * - ``Map``
     - ``id``, ``input`` (the result to iterate over), ``over`` (an axis label), ``body`` (steps; ``$item`` is the current slice), ``output`` (a body step; default the last)
     - ``out``
   * - ``Fold``
     - as ``Map``, plus ``carry: {init, next}``: ``$carry`` in the body is ``init`` (``$item``, the first slice, or an earlier step) at the first index, then what the body port ``next`` made at the index before (see :ref:`workflows-fold`)
     - ``out``, ``carry`` (the last carried value)
   * - ``Save``
     - ``id``, ``input`` (one reference), ``fmt``, ``path_template``
     - none

A reference is ``"step"`` (the step's only, or first, port) or
``"step.port"``. Step ids use letters, digits, ``_`` and ``-``. In a
workflow file each step names its type with ``step:`` (``kind:`` is
accepted as well). The seven kinds above are the built-ins of a **step-type
registry** (``register_step_type`` in ``imswitch.imcommon.model.workflow.steps``,
where the schema lives since it is shared with the workflow editor and
ImControl; ``imswitch.improcess.workflows.steps`` re-exports it, as
``imswitch.improcess.model.workfloweditor`` and
``imswitch.improcess.view.workfloweditor`` re-export the editor from
``imswitch.imcommon.model.workfloweditor`` and ``imswitch.imcommon.view.workfloweditor``):
another package may register a kind of its own, with the class that
represents it and a callable the runner hands such a step to, and
``step_kinds()`` lists what is known. A file naming a kind nobody
registered is refused when it is loaded, with the known kinds in the
message.

Parameters and defaults
-----------------------

``params`` holds only what you change. Everything else takes the plugin's
**widget default** — the value a freshly opened parameter panel would have
handed the plugin — from ``default_params()``, which is pinned to the widget
by a test. ``python -m imswitch.improcess.workflows list`` prints every
plugin's id, version, ports and defaults; with ``--json`` it also prints
each parameter's **field** (its type, choices, bounds, unit and help) from
the plugin's ``param_spec()``, which is what the workflow editor builds its
forms from (see :ref:`workflows-editor`).

The keys a step may set are the plugin's ``param_keys()``: its defaults plus
any ``extra_param_keys`` it declares for settings no widget default names
(MoNaLISA's ``scan_params``). An unknown key is a validation error for
every step kind — reconstructions included — and a plugin with no
parameters accepts none; a typo cannot become a silent no-op. A
``consolidate`` step takes no parameters at all, because ``consolidate()``
takes none, and the provenance never records settings a step did not use.

A reconstructor may complete its parameters from the data before running
(``prepare_params``): MoNaLISA fills ``scan_params`` from the recording's
acquisition attributes exactly as the GUI does when the file is opened, so a
workflow need not spell out the scan geometry unless it wants to override
it.

**A parameter written in the file is used as written; one left out takes the
plugin default, except the few a reconstructor takes from its input
(``pixel_size_nm`` for MoNaLISA and the lattice reconstructor, which read
the voxel size a deskew wrote), and the provenance records what was used.**
"Written" means a key in the step's ``params``, including one a control or
``--set`` sets, so ``pixel_size_nm: 77.0`` stays 77.0 even though 77.0 is the
default; leave the key out to take the input's. A replay writes every
recorded value, so it reproduces the run. In the GUI the parameter panel shows the
pixel size of the selected input and follows each newly selected input until
you type one; a typed value stays across selections, the panel says what the
file would have given, and **Settings... > Use the file's value** hands it back.
A headless run asks the same function, so the panel's value and a workflow's
are the same for the same input. In order: a result's ``pixel_size_nm``;
``monalisa:camera_pixel_nm``, ``camera_pixel_nm``, ``ome:PhysicalSizeX``; the
``Detector:<name>:Pixel size`` of the detector the data was recorded with (never
"the first detector found": with several detectors and none identified, no value
is taken). ``element_size_um`` is not used: for a scan-driven recording it is the
scan step. An input that declares none gives the plugin default, which the
panel says is assumed and a run logs once. The value on screen is the one that
runs and the one an exported workflow writes.

Ports
-----

A processor declares its output ports through ``output_spec(params)``:

* one port, ``out``, for the ordinary one-in-one-out processor;
* named ports when there are several (``subtract-background`` with
  ``output_background: true`` yields ``signal`` and ``background``);
* a **pattern** when the ports depend on the data (``stack-split`` and
  ``channel-split`` yield one port per slice, as many as the input has,
  named after the split axis and the index along it: ``C0, C1, …`` for
  channels, ``Z0, Z1, …`` for a Z split). With an explicit ``axis`` the
  pattern names that axis (``axis: C`` declares ``C0``, ``C1`` … and
  nothing else, ignoring case), so a reference to ``split.C0`` from a
  split along Z is refused before anything runs; ``axis: Auto`` lets the
  data choose and declares any letter-and-number port. Whether ``C3``
  exists when the data has two channels is still only known once the
  split has run, and is reported at the reference that needs it.

Every port also has a **kind**, declared by the plugin (``output_kind``): a
Source's port carries the recording; the others carry ``image``, ``labels``,
``table``, ``curve``, ``localization``, ``rgb`` or ``composite`` results,
``points`` (coordinates tagged with the frame of reference they are measured
in), ``value`` (one number) or ``event`` (a yes/no with a payload), or
``any`` when it depends on the run (the Python step).  ``validate`` refuses a
step whose input has a *declared* kind the processor does not accept (FRC's
curve into a filter); a port of kind ``any`` or ``unknown`` (a plugin that
declares none) is never refused before the run, and the runner checks the
real result then, as it always has.

``validate`` checks every reference against the declared ports or pattern
before anything runs, and the runner checks the ports actually produced
against the declaration after each step. A single-input processor given
several inputs runs once per input; the second result onwards is the port
with the input's position appended (``out``, ``out1``, ``out2`` …).

Multi-input processors (``channel-merge``, ``image-calculator``,
``colocalization``, ``frc`` …) take their inputs in the order listed.

.. _workflows-python-steps:

.. _workflows-chaining:

Chaining reconstructors
-----------------------

**Any image result can feed a reconstructor.** A ``Reconstruct`` step reads
a source *or* any step that produces an image: a Python step's reshape, a
crop, another reconstruction. The result is handed to the reconstructor as a
recording would be, with its axes, scales and attributes, and the new
result's provenance continues the whole chain before it. Whether a
reconstructor can take an input is decided from the data (its axes and
attributes), never from where it came from. The exception is a
reconstructor that reads its *recording file* (tiling, time-lapse,
polarisation map, widefield-STARSS): it takes only a source, and validation
and the editor say so before anything runs. Which reconstructor does what is
in the table under :ref:`improcess-input-contract`.

**A Python step carries metadata on.** Its outputs inherit the first input's
attributes (``make_result(..., inherit_attrs=False)`` to start empty) and
may set their own (``attrs={"geometry": "skewed"}``), so a reshape keeps,
for example, the SNOUTY geometry a later deskew needs. The code reads them as
``attrs``.

.. _workflows-loops:

Loops: auto-indexing, map and fold
----------------------------------

A workflow loops over the indices of an axis the data already has -- T, C, a
position -- a number of times fixed by that axis. Nothing repeats "until"
something happens, so every run can be replayed from what its provenance
recorded (an iteration to convergence belongs inside one plugin). There are
three ways to loop; take the first one that does what you want.

**1. Auto-indexing: nothing to write.** A plugin may declare the axes one
call works on, its *core dims* (SNOUTY: one ``(Z, Y, X)`` stack; MoNaLISA:
one ``(frames, Y, X)`` scan). Given more axes than that, the runner calls it
once per index of the axes in front and stacks the outputs with those axes
kept in front, as a LabVIEW loop auto-indexes an array. Nothing is written
for it in the workflow; the provenance records it once, as
``iterated_over: {T: 120}``, and a replay loops again. A step that wants the
whole stack in one call sets ``params: {_iterate: false}``. Progress reads
``deskew [T=3/120]``; a cancel stops between indices and leaves no half
result. Only axes that are *declared* are looped: a raw file that names no
axes gets labels guessed from its rank, and is handed to the plugin whole,
as before. The parameters are prepared once, from the whole input, and are
the same for every index. The stacked result keeps only the attributes
every index agrees on.

**A series: a timelapse stored one source per timepoint.** A source that is one
timepoint of a lapse recorded one file (or one group, or one tiling folder)
per timepoint can be reconstructed whole: ``params: {_series: all}`` on the
reconstruct step stacks every timepoint along ``T``, ``_series: range`` with
``_series_first`` / ``_series_last`` / ``_series_step`` takes some, and
``_series_missing`` (``skip``, ``zeros``, ``nan``) and ``_series_shapes``
(``refuse``, ``pad_origin``, ``pad_center``) say what a missing timepoint and
outputs of different sizes become. They are reserved like ``_iterate`` -- not
among the plugin's own parameters, but accepted on every step whose plugin
supports series, shown in the editor's form under *Series*, and recorded and
replayed with the step. Without ``_series`` a step reconstructs the source it
is bound to, as always; a source that is not part of a series ignores them.
A series is the outermost loop and only exists across sources, so it composes
with auto-indexing (each timepoint is looped over its own axes) and a ``map``
body, whose inputs are results, never expands one. See :ref:`improcess-series`.
The tiling mosaic reads a timelapse of tilings itself, on one common canvas.

**2. map: a group of steps per index.** For a chain whose intermediates are
only wanted frame by frame (or would not fit in memory for the whole
time-lapse), a ``map`` step runs its ``body`` once per index of one axis and
stacks its ``output``::

    - step: map
      id: per_t
      input: reshape
      over: T
      body:
        - {step: reconstruct, id: deskew, reconstructor: snouty, params: {...}, inputs: [$item]}
        - {step: process, id: crop, processor: python, params: {code: ...}, inputs: [deskew]}
        - {step: reconstruct, id: mona, reconstructor: monalisa, params: {...}, inputs: [crop]}
      output: mona

A body step reads the current slice as ``$item`` and may read any earlier
step of the workflow (that result is the same for every index). The indices
are independent of each other. A body step still auto-indexes over any axes
its slice has beyond its core dims. Each index runs the body as a workflow
of its own, so a plugin that prepares parameters from its input does so per
index. The provenance records one node: the body as written, each body
step's own record (plugin, version, encoded parameters, replayable),
``iterated_over``, and the parameters of any body step that differed
between indices; a body step that cannot be replayed makes the map
unreplayable with its reason (:ref:`improcess-provenance-loops`). Replay
rebuilds the map.

**3. fold: an index needs something from the one before.** A ``fold`` is a
map whose indices hand a value on -- LabVIEW's shift register. The body
reads it as ``$carry``; ``carry.init`` says what it is at the first index,
``carry.next`` which body port the next index finds there::

    - step: fold
      id: registered
      input: view
      over: T
      carry: {init: $item, next: frame}     # start from the first slice; carry the registered frame on
      body:
        - {step: process, id: pair, processor: stack-combine, params: {mode: stack, axis_label: T},
           inputs: [$carry, $item]}
        - {step: process, id: align, processor: drift-correct, params: {mode: reference}, inputs: [pair]}
        - {step: process, id: frame, processor: projection, params: {axis: T, start: 1, stop: 2},
           inputs: [align]}
      output: frame

How the value travels, for three indices:

.. code-block:: text

                  slice T=1           slice T=2           slice T=3
                     | $item             | $item             | $item
                     v                   v                   v
                +----------+   next  +----------+   next  +----------+   next
   carry.init ->|   body   |-------->|   body   |-------->|   body   |--------> port "carry"
     ($carry)   +----------+ ($carry)+----------+ ($carry)+----------+         (the last value)
                     | output            | output            | output
                     v                   v                   v
                [ stacked along T, exactly as a map stacks ]------------------> port "out"

The indices therefore run one after the other, in order. Everything else is
the map's: the same slicing, the same stacked output, the same progress and
cancel, one provenance node.

.. _workflows-which-loop:

Which one
~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 55 45

   * - I want …
     - Use
   * - one plugin on every T (C, position) of a stack
     - nothing: auto-indexing does it
   * - one plugin on the whole stack in one call
     - ``params: {_iterate: false}``
   * - several steps per index, only the end result kept
     - ``map``
   * - every index compared with one reference made before the loop (frame 0, a dark image)
     - ``map``, its body reading that step
   * - each index to use what the index before made (register to the previous, registered frame)
     - ``fold`` with ``carry.next`` the step that made it
   * - something taken from the first index and kept for all (frame 0 as reference)
     - ``fold`` with ``carry: {init: $item, next: $carry}``
   * - a running estimate (background, bleaching) and its final value
     - ``fold``; the final value is its ``carry`` port
   * - to repeat until something converges
     - not a workflow step: do it inside one plugin

.. _workflows-fold:

The fold, in full
~~~~~~~~~~~~~~~~~

**Keys.** ``id``, ``input``, ``over``, ``body`` and ``output`` as for a map
(``output`` defaults to the last body step), plus ``carry``:

``carry.init`` (required)
    What ``$carry`` holds at the first index: ``$item`` -- the first slice
    itself, so the body compares the first frame with itself (a running
    reference starts there: frame 0 is registered to frame 0) -- or a
    reference to an earlier step of the workflow, ``seed`` or ``seed.port``
    (a reference image, a dark frame, a starting estimate made before the
    loop).
``carry.next`` (required)
    Where the value for the next index comes from: a body step's port
    (``frame``, ``fit.background``), or ``$carry`` to keep the value as it
    is (with ``init: $item``: the first slice, for every index).

**The first index.** ``$carry`` is never empty: most steps refuse a missing
input, so a fold whose ``$carry`` were "nothing" at the first index would
make every step that reads it a special case. A fold without ``init`` (or
with ``init: null``) still loads, and validation says what to write::

    fold 'registered': carry.init is not set, so $carry would hold nothing at the first
    index. Write 'init: $item' to start from the first slice itself (a running reference:
    the first frame is registered to itself), or 'init: <step>' to start from a result
    made before the loop

**What may be carried.** Any result a port can make: an image, labels,
points, a table, a value. It stays one kind from index to index: ``init``'s
kind must be the kind ``next`` makes, and every body step that reads
``$carry`` must accept it. Both are checked by ``validate`` where the kinds
are declared, as cables are (a Python step declares its kind only when its
``ports`` say so, ``out:value``); otherwise the run checks the real result
after the first index and stops. An image or labels also keeps its shape: a
``next`` that crops or grows it stops the run (crop or pad it to a fixed size
in the body); points, a table or a value may change their length. The Python
step reads images, labels and composites, so a running number that a Python
step should read is carried as an image (a ``1×1`` one will do).

**Ports.** ``out`` is the body's ``output`` stacked along ``over``, exactly as
a map stacks it (named after the input, the attributes every index agrees on,
the memory guard after the first index). ``carry`` is the value ``next`` had
after the last index (``registered.carry``): a final background estimate, the
last reference, a track. Both can be read by later steps and saved, and both
results carry the same provenance node.

**Errors** -- before anything runs, unless it says *the run*:

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Message (abridged)
     - What to change
   * - ``carry.init is not set``
     - add ``init: $item`` or ``init: <step>``
   * - ``carry needs 'next'`` (the file does not load)
     - add ``next``: the body port to carry on, or ``$carry``
   * - ``carry.next cannot be $item`` / ``carry.init '$carry' is not $item or a step`` (the file does not load)
     - ``$item`` is not carried; ``$carry`` has no value before the first index
   * - ``carry.next 'x' is not a step of its body``
     - name a body step's port
   * - ``carry.init 'x' is a step of its body, which has not run at the first index``
     - use ``$item`` or an earlier step
   * - ``$carry starts as image (the first slice) but carry.next 'x' makes value results``
     - carry one kind: change ``init`` or ``next``
   * - ``in the body, x: 'python' does not accept value results, which $carry holds``
     - read ``$carry`` with a step that takes that kind
   * - the run: ``at T=3/120, carry.next 'x' made a value result, but $carry holds image results``
     - as above, for kinds only the run could see
   * - the run: ``at T=3/120, carry.next 'x' changed the shape of $carry from (64, 64) to (60, 64)``
     - keep the carried image one size
   * - ``body step 'x' reads $carry, which only a fold has`` (on a map)
     - make the step a fold, or read ``$item``
   * - ``a map step ('x') is not allowed in a body: maps and folds do not nest``
     - see below

**What a fold cannot do**, as for a map: be bypassed, or have a bypassed
body step; be the target of a control, or have a body step that is one; hold
a ``save`` in its body (save its ``out`` or ``carry`` port instead); hand
``$item`` or ``$carry`` to a reconstructor that reads its recording file
(tiling, time-lapse, polarisation map, widefield-STARSS). A fold *can* read a
bypassed step: its ``input``, a body's read of an outer step and
``carry.init`` all read what that step passes through (see *Maps and folds*
under :ref:`workflows-controls`). **Maps and folds do not nest**: a map or
fold in a body is refused. Loop the inner axis with a map or fold of its own
before or after this one, or let auto-indexing loop it: a body step still
auto-indexes over the axes its slice has beyond its core dims.

**Provenance and replay.** One ``fold`` node, recorded as a map's (``body``,
``body_steps``, ``body_params_by_index``, ``iterated_over``, ``broadcast``),
with outputs ``out`` and ``carry`` and ``carry: {init, next}``; an ``init``
read from an earlier step is also the node's last input (``init_input`` says
which), so the graph links to what the first index read. Replay rebuilds the
fold, ``carry.init`` pointed at the replayed step, and reproduces the result
bit for bit; a body step that cannot be replayed makes the fold
unreplayable with its reason, as for a map.

Three folds
~~~~~~~~~~~

Each is a whole workflow file; the guide's test runs all three on a
synthetic drifting stack.

**(a) A running reference** -- each frame registered to the frame before it,
as registered. A map against frame 0 loses track once the sample has changed;
the fold follows it (``examples/improcess_workflows/drift_fold_vs_map.py``
shows both on the same stack):

.. code-block:: yaml

   name: fold-running-reference
   steps:
     - {step: source, id: raw}
     - {step: reconstruct, id: view, reconstructor: view-only, inputs: [raw]}
     - step: fold
       id: registered
       input: view
       over: T
       carry: {init: $item, next: frame}
       body:
         - {step: process, id: pair, processor: stack-combine, params: {mode: stack, axis_label: T}, inputs: [$carry, $item]}
         - {step: process, id: align, processor: drift-correct, params: {mode: reference, upsample_factor: 20}, inputs: [pair]}
         - {step: process, id: frame, processor: projection, params: {axis: T, start: 1, stop: 2}, inputs: [align]}
       output: frame

**(b) Decided on the first index, kept for all** -- every frame scaled to the
first frame's mean brightness (``next: $carry`` keeps the first slice).
Something that can be computed before the loop is as well computed there and
read from a map's body; ``init: $item`` saves that step:

.. code-block:: yaml

   name: fold-first-frame
   steps:
     - {step: source, id: raw}
     - {step: reconstruct, id: view, reconstructor: view-only, inputs: [raw]}
     - step: fold
       id: levelled
       input: view
       over: T
       carry: {init: $item, next: $carry}
       body:
         - {step: process, id: level, processor: python, inputs: [$item, $carry],
            params: {code: "out = make_result(data * (inputs[1].mean() / data.mean()), axes=axes)"}}

**(c) A running estimate** -- a background that follows the frames (an
exponential average), subtracted from each; its final value is saved from
the ``carry`` port:

.. code-block:: yaml

   name: fold-running-background
   steps:
     - {step: source, id: raw}
     - {step: reconstruct, id: view, reconstructor: view-only, inputs: [raw]}
     - step: fold
       id: cleaned
       input: view
       over: T
       carry: {init: $item, next: background}
       body:
         - {step: process, id: background, processor: python, inputs: [$item, $carry],
            params: {code: "out = make_result(0.9 * inputs[1] + 0.1 * data, axes=axes)"}}
         - {step: process, id: minus, processor: python, inputs: [$item, background],
            params: {code: "out = make_result(data - inputs[1], axes=axes)"}}
       output: minus
     - {step: save, id: final_background, input: cleaned.carry, fmt: tiff}

``examples/improcess_workflows/snouty_side_by_side_timelapse.py`` runs a map
on a synthetic time-lapse filed as one 3D array (the timepoints side by side
along X): reshape → SNOUTY → crop → MoNaLISA, auto-indexed and as a map,
and checks that they agree.

Python steps
------------

The ``python`` processor runs a few lines of Python as a step, for a
transformation no processor covers.  Its two parameters are the ``code`` and
the ``ports`` it produces (comma-separated, ``out`` by default); a later step
refers to a port like any other (``split.a``), and ``validate`` checks the
reference against ``ports`` before anything runs. The step's provenance names
every package the code imports with its installed version
(``python.import.<distribution>``, read from the code, nothing imported), so a
replay on another installation says when one changed, and *report* pins them::

    - step: process
      id: split
      processor: python
      params:
        ports: a, b
        code: |
          ax = 0
          group = (np.arange(data.shape[ax]) // 3) % 2
          outputs = {
              "a": np.take(data, np.flatnonzero(group == 0), axis=ax),
              "b": np.take(data, np.flatnonzero(group == 1), axis=ax),
          }
      inputs: [rec]
    - step: process
      id: blur
      processor: filter
      params: {radius: 1.0}
      inputs: [split.a]

Saving a workflow writes a multi-line parameter in YAML **block style**
(``code: |``), so a file reads like the script it carries rather than a quoted
line full of ``\n``; it loads back to exactly the same text.  The code is
recorded whole in the provenance of every result the step makes, which is what
lets **Export workflow of current result…** and replay reproduce it.  What the
code can use, the rules for its outputs and how errors are reported are in
:ref:`improcess-python-step`; a runnable file is
``examples/improcess_workflows/python_step_interleave.yaml``.

The code runs with the full access of the process, so a workflow file from
someone else can run their code: the GUI asks once before running a file that
contains Python steps.  The command line does not ask.

Saves
-----

``Save`` writes through the staged save protocol: every file is planned,
written to a staging directory beside the target, and published by atomic
rename with companions before the primary; the receipt on the report lists
exactly what was published. Outputs are **never overwritten** unless the run
is given ``overwrite=True`` (``--overwrite``).

``path_template`` placeholders: ``{out_dir}``, ``{source_stem}`` (the first
source's file name without suffixes), ``{step}`` (the save step's id),
``{input_step}``, ``{name}`` (the result's display name), ``{fmt}``,
``{ext}`` (the format's default suffix: ``.ome.tif``, ``.h5``, ``.ome.zarr``,
``.csv`` also for ``thunderstorm``, ``.hdf5`` for ``picasso``, ``.tif`` for
``imagej``, ``.json``).
The default is ``{out_dir}/{source_stem}_{step}{ext}``. A template that
resolves outside the output directory (through ``..`` or an absolute
path elsewhere) is refused.

Formats are what the result type supports (``tiff``, ``hdf5``, ``zarr``;
``csv`` / ``picasso`` / ``thunderstorm`` for localizations; ``imagej`` for MoNaLISA's classic
hyperstack). A format the type cannot write fails validation of the save
step at run time, before any file is touched.

Sources and binding
===================

A ``Source`` with a ``path`` is self-contained. A ``Source`` without one is
**bound** at run time, which is how one workflow serves a whole folder:

.. code-block:: bash

   # one source: bind each input in turn
   python -m imswitch.improcess.workflows run wf.yaml --input a.h5 b.h5 c.h5 --out results/

   # a container with several datasets: name the dataset
   python -m imswitch.improcess.workflows run wf.yaml --input a.h5::camera2 --out results/

   # several sources: one manifest column per source id
   #   left,right,right.dataset
   #   scan_0001.h5,scan_0002.h5,camera2
   python -m imswitch.improcess.workflows run wf.yaml --manifest pairs.csv --out results/

   # or bind explicitly
   python -m imswitch.improcess.workflows run wf.yaml --bind left=a.h5 --bind right=b.h5::camera2 --out results/

Relative source paths resolve against the workflow file's directory, or
against ``--source-root``. A multi-dataset container without a dataset name
is an error that lists the datasets, never a guess. Any file inside a
tiling run (a tile, the mosaic, the manifest) binds as a manifest-backed
source that the ``tiling-mosaic`` reconstructor understands.

From Python, ``bindings_for_inputs(workflow, paths)`` and
``bindings_from_manifest(csv, source_ids)`` produce the per-run bindings,
and ``run_over`` runs them:

.. code-block:: python

   from imswitch.improcess.workflows import bindings_for_inputs, run_over

   batch = run_over(wf, bindings_for_inputs(wf, paths), registry=registry, out_dir="results")
   batch.write_summary("results/summary.csv")     # one row per input: ok, error, failed step, files
   for row in batch.failures:
       print(row.bindings, row.failed_step, row.error)

One failing input is one row in the summary; the others still run. A
manifest column that is neither a source id, ``<id>.dataset`` nor a
control (:ref:`workflows-controls`) is ignored, as notes columns are, and
said once on the console and in the summary's warnings, so a typo in a
header does not pass unnoticed.

Runs and reports
================

``run(workflow, registry=…, bindings=…, out_dir=…)`` executes the steps in
order and returns a ``RunReport``: results keyed by ``step.port``
(``report.result("blur")``, ``report.ports_of("split")``), the save
receipts, warnings, and — on failure — ``failed_step`` and ``error``
(raised as ``RunError`` with the report attached as ``exc.report``). Use it
as a context manager, or call ``report.close()``, so the sources it opened
are released.

``bootstrap_registry()`` builds a **fresh** plugin registry for the run —
every built-in unless a setup's ``processing`` block (or explicit id lists)
narrows it, plus the drop-in plugins from the user plugins folder — and
stamps each plugin's version (the ImSwitch2 version for
built-ins, a digest of the file for drop-ins). Every call returns a new
registry; two runs share plugin instances only if you pass the same
registry object to both. The command line never does: each batch row gets
its own registry.

Two run modes are kept apart on purpose:

* ``run`` (the default) binds whatever sources it is given: apply this
  recipe to new data.
* ``replay`` verifies each source against what was recorded: a binding may
  relocate the file but not point at a different dataset or kind of
  source, and every recorded fingerprint field (shape, dtype, size,
  modification time, attribute digest, tiling manifest) must be present
  now and equal — a field that cannot be determined today is a mismatch,
  not a pass. Those fields cannot tell two files of the same shape and size
  apart by content; for that, record a hash when running
  (``hash_sources=True`` / ``--hash-sources``, one read pass over each
  source) and replay with ``verify_hash=True`` / ``--verify-hash``, which
  requires the recorded hash and compares it. ``allow_drift`` downgrades a
  mismatch to a warning — and then it is a run, not a replay: the report's
  ``mode`` becomes ``"run"``.

``run_over`` accepts either a registry or a zero-argument factory
(``bootstrap_registry`` itself); with a factory every row gets fresh plugin
instances, so a plugin that caches state cannot carry it from one input to
the next.

A row that fails after one of its ``Save`` steps has already published a
file is reported with ``ok = False`` **and** the files written before the
failure in ``files``, with ``partial = True``. A save that fails rolls back
what it published; if the rollback itself cannot remove or restore a file,
the ``SaveError`` names every path left behind rather than reporting only
the original error. A save that succeeds but cannot remove its own
staging or backup directory still returns its receipt, with those
directories listed in ``SaveReceipt.leftovers`` and a warning logged. Partial files are left in place (they
are complete, receipted files of an earlier step), and the summary CSV
carries the ``partial`` column so nobody has to guess whether a failed row
left anything behind.

.. _workflows-controls:

Controls and bypass
===================

Two optional features make a workflow file **schema 2**: *controls*, named
values a run can set without editing the file, and *bypass*, a step kept in
the file but left out of the run. A file that uses neither is written as
schema 1, exactly as before, so editing an old file does not make it
unreadable on an older ImSwitch.

Controls
--------

A control names one value and the step parameters it sets:

.. code-block:: yaml

   name: split-process-merge
   schema: 2
   controls:
     - name: radius
       targets: [smooth.radius, sharp.radius]
       label: Filter radius
       help: Radius of both channel filters, in pixels
     - name: method
       targets: [smooth.method]
   steps:
     - {step: source, id: raw}
     - {step: reconstruct, id: rec, reconstructor: view-only, inputs: [raw]}
     - {step: process, id: split, processor: stack-split, params: {axis: C}, inputs: [rec]}
     - {step: process, id: smooth, processor: filter, params: {method: gaussian, radius: 2.0}, inputs: [split.C0]}
     - {step: process, id: sharp, processor: filter, params: {method: median, radius: 2.0}, inputs: [split.C1]}
     - {step: process, id: merge, processor: channel-merge, inputs: [smooth, sharp]}
     - {step: save, id: out, input: merge, fmt: hdf5, path_template: "{out_dir}/{source_stem}_diamond{ext}"}

.. list-table::
   :header-rows: 1
   :widths: 14 86

   * - Key
     - Meaning
   * - ``name``
     - What the value is set by: ``--set radius=3``, a manifest column
       ``radius``, the run dialog. Letters, digits and ``_``, not starting
       with a digit; unique; not the id of a step (a manifest column could
       not tell them apart).
   * - ``targets``
     - A non-empty list of ``step.param``, parameters of ``reconstruct`` or
       ``process`` steps.
   * - ``label``, ``help``
     - Optional; shown in dialogs and by ``controls``. Default: the first
       target's field label and help.

Any other key in a control (``target``, ``default`` …) is refused, so a typo
is not ignored. The list's order is the order dialogs show.

**The value lives in the steps.** A control has no default of its own: its
value is the value its targets hold in ``params``. Dropping ``controls`` from
a file changes nothing it computes. The targets must agree, and validation
names each value when they do not (``its targets disagree (smooth.radius =
2.0, sharp.radius = 1.0); a control has one value``).

**What a control may target.** A parameter the plugin declares, of field type
``int``, ``float``, ``bool``, ``text``, ``select`` or ``path`` (not ``code``,
``json`` or ``multiselect``), and not a Python step's ``ports``, which are its
outputs. A parameter is the target of at most one control. Sources are set by
bindings and Save paths by ``--out``, so neither can be a target; nor can a
``map`` or ``fold`` or any step in a body (see *Maps and folds* under
Bypass).

**The control's field** combines its targets' fields: the same type and, for
a ``select``, the same choices; the same unit; bounds that all of them
accept (the largest minimum, the smallest maximum); ``null`` only if every
target allows it; the most decimals and the smallest step of any target; a
reset value only when the targets share a default. Targets that cannot
share one value (two units, two choice lists, bounds that do not overlap) are
refused.

**Active and inactive targets.** A target on a bypassed step is *inactive*:
its value is not compared and it takes no part in the field. So is a target
in a step the run does not run: the reconstruction that *Run workflow on
selected results…* replaces by the selected result, or a step outside a
partial run. A control whose targets are all inactive in the file is a note
(``control 'method' has no effect while smooth is bypassed``), not an error;
a value given for it in a run is an error, because it would change nothing::

   control 'method': has no active target in this run, so a value would change nothing: smooth.method (bypassed)

Setting values
--------------

Values come from three places, each overriding the one before: the file
(the targets' values) → values for the whole run (``--set``, the run dialog,
``controls=`` in Python) → a manifest row (a cell). An empty cell is no
value, so the run-wide value applies.

.. code-block:: bash

   python -m imswitch.improcess.workflows controls wf.yaml            # what can be set
   python -m imswitch.improcess.workflows validate wf.yaml --set radius=3
   python -m imswitch.improcess.workflows run wf.yaml --input a.h5 b.h5 --out results/ --set radius=3 --set method=median

   # per-file values: a column per control beside the source columns
   #   raw,radius
   #   a.h5,2.5
   #   b.h5,
   python -m imswitch.improcess.workflows run wf.yaml --manifest runs.csv --out results/ --set radius=3

In the last example ``a.h5`` runs with radius 2.5 and ``b.h5`` with 3.

**In ImProcess**, **Workflows → Run workflow…**, **Run workflow on selected
results…** and **Run workflow over files…** ask for a file's controls before
running it (after the question about Python code, when it has some): one
field per control, from its combined field, with its label and help, filled
with the file's values. Only the values you change are sent: a control left
as it is runs with exactly the file's value. The values hold for that run, or
for every file of a run over files, and are not written to the file;
**Cancel** runs nothing. A
control that has no effect in that run is listed greyed with the reason and
sends no value: its steps are bypassed, or, on selected results, it sets the
reconstruction the selected result replaces. The status line names the
values the run used. A file without controls opens no dialog, and runs
started from the editor do not ask (there a control's value is in its
steps).

.. image:: ./images/workflow-editor/run_dialog.png
   :alt: The values dialog for a workflow with two controls, one greyed because its step is bypassed

``--set`` takes ``name=TEXT`` (everything after the first ``=``); a manifest
cell is the same text, and both are read by the **target field's type**, not
as YAML, so ``001`` stays text in a text field and ``on`` is no boolean:

.. list-table::
   :header-rows: 1
   :widths: 18 42 40

   * - Field
     - Accepts
     - Becomes
   * - ``int``
     - ``[+-]?[0-9]+``
     - an integer (``007`` → 7)
   * - ``float``
     - a decimal or scientific number (``2``, ``2.5``, ``-1e-3``); ``nan``
       and ``inf`` are refused
     - a float (``3`` → 3.0)
   * - ``bool``
     - ``true`` or ``false``, any case (``on``, ``yes``, ``1`` are refused)
     - a boolean
   * - ``select``
     - the text of exactly one choice
     - that choice, typed (``1`` matches the choice 1, an integer)
   * - ``text``, ``path``
     - anything
     - the text as written

Three special forms: ``null`` is no value at all (``None``), allowed only
when the control's field allows it; ``''`` is the empty text; and a value in
single quotes is literal text (``'null'`` is the word *null*; ``''`` inside
quotes is one quote), for ``text``, ``path`` and ``select`` fields only.
``--set radius=`` with nothing after ``=`` is refused (``no value; write ''
for empty text or null for none``). The converted value is then checked
against the control's field and each target's own checks.

What a run writes into the steps, records in the provenance of its results
and lists in the summary is the converted value: ``3`` and ``3.0`` given to
a float field are the same run.

**Errors.** A bad ``--set`` (unknown name, a value that does not convert, a
control with no active target) refuses the whole run before anything is
opened (exit status 2 for ``run``, 1 for ``validate``). In a manifest, a
column whose control has no active target refuses the batch as soon as one
of its cells is filled; a bad cell fails only its row, without running it::

   line 2, column radius: 'abc' is not a number (nan and inf are not accepted)

**Summary.** The batch summary has a ``control:<name>`` column per control,
holding the value each row ran with (the file's when none was given, empty
for an inactive control), and a ``bypassed`` column.

**From Python**:

.. code-block:: python

   from imswitch.improcess.workflows import prepare_run, rows_from_manifest, run, run_over

   with run(wf, registry=registry, out_dir="results", controls={"radius": 3.0}) as report:
       print(report.controls)                     # {'radius': 3.0}

   rows = rows_from_manifest("runs.csv", wf)      # bindings and cells, line by line
   batch = run_over(wf, rows, registry=registry, out_dir="results", controls={"radius": 3.0})

   prepared = prepare_run(wf, registry=registry, values={"radius": 3.0})
   prepared.workflow                              # what will run: schema 1, values in its steps

Typed values (``3.0``, ``True``) are checked against the field as they are;
``ControlText("3")`` is read by the rules above, as ``--set`` is.
``describe_controls(wf, registry)`` returns what ``controls --json`` prints.

**Provenance and replay.** A result records the parameters it was made with,
so a control's value is recorded as the parameter it set. Replay and
*Export workflow of current result…* write a schema-1 workflow with the
values in its steps and no controls: the record says what ran.

Bypass
------

``bypass: true`` on a ``process`` or ``save`` step keeps the step in the
file, parameters and cables included, but leaves it out of the run:

.. code-block:: yaml

   - {step: process, id: smooth, processor: filter, params: {method: gaussian, radius: 2.0},
      inputs: [split.C0], bypass: true}
   - {step: save, id: preview, input: merge, fmt: tiff, bypass: true}

* A bypassed ``process`` step is taken out before the run, and every step
  that read it reads its input instead (through several bypassed steps in a
  row). The kinds are then checked against the real producer: a step that
  takes labels is refused when the step that would have made them is
  bypassed.
* A bypassed ``save`` writes nothing.
* A ``save`` that reads a bypassed step saves its input; ``{input_step}`` in
  its path template names the step that made the data.
* A bypassed step's plugin need not be installed, and its parameters are not
  checked: it never runs.

What may be bypassed: only ``process`` and ``save`` steps; a ``process`` step
with exactly one input; and only when every step reading it reads its main
port (``smooth`` or ``smooth.out``). A split's ``C0`` or a Python step's named
outputs have nothing to stand for them (``split: cannot be bypassed:
'smooth' reads its port 'C0', which nothing would stand for``). A binding
cannot name a bypassed step; bind the step it passes through instead.

**Maps and folds.** A ``map`` or ``fold`` step cannot be bypassed, and neither
can a step in its body: it has no single result to pass through, and its body
is one unit that runs once per index (``bypass`` on any of them is refused
when the file loads). A map or fold *can read* a bypassed step, and then reads
what that step passes through: its ``input``, a read of an outer step in its
body, and a fold's ``carry.init`` are all pointed at the bypassed step's own
input, so the run is the one of the workflow written without the step (and
the recorded body and carry name the step that really made the data). A body
read of a port other than the main one keeps the step from being bypassed,
like any other reader. Controls follow the same line: a control sets a
parameter of a top-level ``reconstruct`` or ``process`` step, including one
that feeds a map or fold (its ``carry.init`` too); it cannot name a map, a
fold or a step in a body. See :ref:`workflows-loops`.

``bypass`` must be ``true`` or ``false``: any other value (``"false"``,
``0``, ``null``) is refused naming the step, so nothing becomes a bypass by
accident. ``RunReport.bypassed`` lists the steps that were left out; their
results are in no report and no provenance graph, so replaying a result
made with a bypassed step gives a workflow without it.

The schema version
------------------

* ``schema: 2`` is written when a workflow has a control or a bypassed step,
  ``schema: 1`` otherwise; ``controls: []`` and ``bypass: false`` are dropped
  when writing.
* A file without ``schema`` is schema 1. The version is a whole number of at
  least 1 (a string of digits is accepted); ``true`` is refused.
* A schema-1 file with a ``controls`` key or a ``bypass`` key, even an empty
  or false one, is refused (``'controls' needs schema: 2``): an older
  ImSwitch would run it differently.
* An ImSwitch that predates schema 2 refuses such a file before reading a
  step (``workflow schema 2 is newer than this ImSwitch understands``), so it
  never runs one without its bypasses.

Testing a workflow
==================

Workflows are testable with synthetic data and no hardware:

.. code-block:: python

   def test_my_workflow(tmp_path):
       raw = write_synthetic_recording(tmp_path / "scan.h5")     # examples/improcess_workflows/_synthetic.py
       registry = bootstrap_registry(user_plugins=False)
       with run(build_workflow(), registry=registry, bindings={"raw": str(raw)}, out_dir=tmp_path) as report:
           assert report.receipts[0].primary.exists()
           assert output_node(report.result("blur"))["params"]["radius"] == 1.5

``validate(workflow, registry)`` returns every issue that can be known
before running (unknown plugins, dangling references, undeclared ports,
wrong arity, unknown parameters, unknown formats); it is what the CLI's
``validate`` prints.

Drop-in plugins in workflows
============================

A processor or reconstructor from the user plugins folder (see
:doc:`improcess`, "Drop-in analysis plugins") is a plugin like any other:
``bootstrap_registry()`` discovers it, its id goes in a ``Process`` or
``Reconstruct`` step, and its version in the provenance is a digest of its
file — **provided it declares its parameter contract**. A plugin that does not override ``default_params()`` (even to
return ``{}``) has declared nothing about what its widget hands ``apply``;
it is GUI-only. ``validate`` refuses a ``Process`` or ``Reconstruct`` step
that names it, ``list`` prints it with a ``GUI-ONLY`` marker and the
reason, and a result it produced in the GUI carries the same reason in its
provenance, so ``replay`` refuses that step too. The same applies to a
plugin whose widget was found to disagree with its declaration. See
:ref:`improcess-headless-contract` for what to declare and how to test it.

.. _workflows-editor:

The workflow editor
===================

**Workflows → Workflow editor…** (the *Workflows* menu, between *Tools* and
*Plugins*, holds every workflow command) opens a window to build, run and save
workflows without writing YAML. A workflow is drawn as a graph: every step is a box,
what it reads comes in on the left and what it makes goes out on the right,
and the cables between them are coloured by what they carry — grey for a
recording, blue for an image, orange for labels, green for a curve, purple
for a table. What the editor offers comes from the code (the same registry a
run uses), so a step it offers is one the runner will find.

.. image:: ./images/workflow-editor/graph.png
   :alt: The workflow editor showing the split-process-merge example after a run

Starting
--------

The editor opens on a **start page** with four ways in:

* **From the recording that is open** in ImProcess: a source bound to it and
  *View only* after it, so the first run works on real data straight away;
* **From what you did to a result**: the steps that made the result selected
  in the reconstruction list, from its history (as **Workflows → Edit workflow of
  current result…** does), with parameters equal to the defaults dropped;
* **From a recipe**: every Python-step snippet in the snippet folder, built
  into *Recording → View only → Python step → Save* (a curve output is saved
  as CSV, anything else as TIFF);
* **A blank canvas**.

Below are the workflows used last and the files in the workflow folder
(``~/ImSwitchConfig/improcess_workflows`` by default). **Workflows → New…** comes
back to this page.

.. image:: ./images/workflow-editor/start.png
   :alt: The start page

Building
--------

* **Add** a step by dragging it from the list on the left onto the canvas
  (the search box narrows the list; recently used steps come first), by
  double-clicking the canvas, or by pressing **Tab** there and typing.
* **Connect** by dragging from an output to an input. While you drag, inputs
  that can take what the cable carries light up and the others dim; a cable
  that does not fit (an image into a step that takes tables, a loop) is
  refused with the reason in the status bar. Dropping a cable on a box
  connects it to the box's first free input. A second cable on a step that
  takes one input **replaces** it; with **Shift** it is **added**, and the
  step then runs once per cable (its outputs are numbered ``out``, ``out1``,
  …). A step that takes several inputs (*Merge channels*) shows a hollow
  input for the next one.
* **Drop a cable in empty space** to pick a step that takes it: the list
  offers only steps that accept what the cable carries — a recording offers
  reconstructions, an image the processing steps that take images, and Save.

  .. image:: ./images/workflow-editor/quick_add.png
     :alt: The step picker offered for an image cable

* **Disconnect** by dragging an input's cable end away (a Save keeps its
  input: delete the Save instead), or move the cable by dropping its end on
  another input. **Drop a new box on a cable** to put it in between.
* A split's outputs (``C0, C1, …``) depend on the data; the box shows the
  ones in use and a hollow next one to drag from.
* **Delete**, **Ctrl+D** (duplicate), **Ctrl+C / Ctrl+X / Ctrl+V** (the
  steps travel as YAML text, so they paste into another workflow too),
  **Ctrl+Z / Ctrl+Shift+Z** for every edit. **Ctrl+G** puts a labelled
  **frame** around the selected steps; drag its title to move it with what
  it holds, its corner to resize it, double-click the title to rename it.
* **F** fits the workflow in the window, **H** (*Tidy up*) lays it out left
  to right; the wheel zooms, dragging with the middle button (press the
  wheel) or Space+drag pans (the empty canvas and the zoom controls' tooltip
  say so). A sideways wheel (a tilted wheel, a mouse driver's auto-scroll)
  does not move the canvas. **Help → Keyboard shortcuts** lists them all.

The **inspector** on the right shows the selected step in words — what it
does, what it takes and makes — then what it reads (each input with its
kind, in order, reorderable for steps that take several), its parameters
(choices are combo boxes, bounded numbers spin boxes with their unit, and a
value that differs from the default can be reset), and for a Python step the
code and its output ports. A Python step's inputs say the name the code
reads them by, next to each input in the inspector and on its ports: the
first is ``data`` (also ``inputs[0]``), the second ``inputs[1]``, and so on
in the order listed (``results[1]`` is the second input's result, for its
name, axes and scales). Only what differs from the defaults is written to
the file. The chip at the top right says whether the workflow can run, or
lists what stops it; clicking an issue selects its step.

**List** (Ctrl+2) shows the same workflow as cards in run order, with who
feeds whom drawn in the gutter; selection, the inspector and undo are
shared with the graph (Ctrl+1). The editor remembers which you used last.

A **map** or **fold** (:ref:`workflows-loops`) is one box, *Map over T* or
*Fold over T*, listing the chain its body runs for each index and its
output. A fold's box also says what it carries and what that starts as
(``carries frame → $carry, first the first slice``) and has two outputs,
``out`` and ``carry``; a ``carry.init`` read from an earlier step comes in on
an input labelled ``carry.init``. It runs, re-runs and caches like any other
step. The body is edited in the file for now; renaming a step the loop reads
renames it in the body and in ``carry.init`` too, and deleting it leaves the
box in place with what is missing listed among the issues.

.. _workflows-editor-controls:

Controls and bypass in the editor
---------------------------------

.. image:: ./images/workflow-editor/bypass.png
   :alt: The diamond with its first filter bypassed: the box is dimmed, and a dashed line shows the data passing through

* **Bypass** (**B** on the canvas, the step's context menu, or *Edit →
  Bypass*) keeps a processing or save step in the file but out of the run
  (:ref:`workflows-controls`). Its box is dimmed, with a grey header and a
  *BYPASSED* strip, and a dashed line from its input to its output shows the
  path the data takes; its output is what it passes on, as the step before it
  made it. List mode greys its card. The inspector says what reads through it
  ("*merge* reads *split.C0* through this step unchanged"), with **Stop
  bypassing**. **B** again, or the button, switches it back on. The action is
  greyed, with the reason as its tooltip, for a step that cannot be bypassed
  (one with several inputs, or one read by a port such as a split's ``C0``).
  Bypassing a step outdates what follows it; switching it back on finds the
  earlier results again while the cache holds them.
* **Expose as control…** in a parameter's context menu (right-click its row
  in the inspector) asks for the control's name, by default the parameter's,
  or offers to add the parameter to an existing control that can take it; the
  parameter then takes that control's value. An exposed row is marked
  ``⇄ name``, and the step's box shows the same mark on its parameter line.
  Editing an exposed parameter sets the control, so every parameter it sets
  changes together; its row's reset is the control's, and *Reset all to
  defaults* leaves it alone.
* **The Controls panel**: with nothing selected (click the canvas
  background), the inspector shows the workflow's name, description and
  controls. Each control has its field, the parameters it sets (click one to
  select its step), **Reset** (to the default its parameters share; greyed
  with the reason when they have different defaults), **Rename…**,
  **Label…** (what the run dialog shows) and **Stop exposing** (the
  parameters keep their value). A control whose parameters are all on
  bypassed steps says it has no effect while they are bypassed, and stays
  editable.

  .. image:: ./images/workflow-editor/controls.png
     :alt: The Controls panel: a radius shared by both filters, and a control with no effect while its step is bypassed
* Runs in the editor take no control values: there a control's value is its
  parameters' value. A partial run (*Run to selected*) never trips over a
  control whose other parameters are outside it.
* The first save that makes a file schema 2 says so in the status bar: the
  file now opens only in this version of ImSwitch or later.

.. _workflows-editor-runs:

Running in the editor
---------------------

**Run** (F5) runs every step that is not up to date; **Run to selected**
(F6) runs the selected step and what it needs. Results stay in the editor:
each box shows its state — done ✓, outdated ↻, running, waiting, failed ✕ —
how long it took, its output (an image, labels in colour, a curve's
sparkline, a table's first rows) and, after a run, a port's tooltip says
what it carried (shape, axes, data type). The inspector shows the selected
step's output larger, with a slider through the planes of a stack, a plot
for a curve or the first rows of a table.

Changing a parameter marks that step and **everything after it outdated**
(dashed, with the old picture dimmed); the next run re-runs only those, and
takes the rest from the cache — the status bar counts them::

    Ran 2 steps in 0.15 s · 3 from the cache

.. image:: ./images/workflow-editor/outdated.png
   :alt: Two steps outdated after a parameter change

A step's results are kept under a fingerprint of everything they depend on:
the plugin and its version, the parameters (a Python step's code is one),
any ROI restriction, and what the step reads — for a source, the file's
path, size and modification time. Renaming a step therefore outdates
nothing. A step whose result may differ from run to run (the Python step:
code may draw random numbers) outdates everything after it each time it is
recomputed, so a partial re-run never mixes results of two runs of it. A
Zarr folder counts by its modification time, so a chunk rewritten in place
without touching the folder goes unnoticed: **Re-run from selected** (or
*Re-run from here* on a box) forgets a step's results and everything after
it and runs it again. The cache is bounded by ``memory.workflowCacheMB``
(see :ref:`improcess-memory-limits`).

**Stop** (Esc) ends a run at the next step, or inside a processing step (a
Python step's loop included); what was made so far stays. Pressing **Run**
during a run queues one more run, which picks up everything changed
meanwhile. When a step fails, its box says why and the steps after it wait;
for a Python step the inspector marks the failing line in the code and shows
what it printed. Fix it and press **Run**: what came before comes from the
cache.

.. image:: ./images/workflow-editor/list_error.png
   :alt: List mode, stopped at a failing Python step

A source runs on its file, or on a recording given **for this session
only** (the file keeps its own setting): drop a file on the source box, or
use *Run on a file…*, *Use the open recording* or *Start from the selected
result* (which uses a result from the reconstruction list instead of
reconstructing, as *Run workflow on selected results…* does) in the
inspector. A workflow whose source has no file says so when it is run.

**Write files** is off by default: a Save step then only says which file it
would write. Turned on, it asks once for the output folder (and whether
files of the same name may be replaced) and Save steps write there.

.. image:: ./images/workflow-editor/curves.png
   :alt: A Python step with curve outputs, files written

Results leave the editor only when you ask: **Show in viewer** shows an
output in the viewer (or a curve in the Graph panel) until the next preview,
without adding it to the reconstruction list; **Pin** adds it to the list as
an ordinary result, with its history. **Auto-run** (off by default) re-runs
the outdated steps up to the selection a moment after each edit, when they
took less than about two seconds last time; it never runs the Python code
of a workflow file you opened until you have run it once yourself, the same
rule as **Workflows → Run workflow…**.

**Run → Run and add every result to the list…** runs the whole workflow as
**Workflows → Run workflow…** does, and **Run on selected results…** applies its
processing to every result selected in the reconstruction list. Relative
source paths in a saved workflow resolve against the file's folder.

The file
--------

Saving writes the steps as the YAML described above; where the boxes are,
and the frames, are kept under ``metadata.editor``, which the runner ignores,
so a file saved by the editor runs unchanged everywhere a workflow runs, and
a file nobody laid out is laid out automatically. Saving rewrites the file:
comments and layout of a hand-written file are not kept.

.. _workflows-replay:

Replay: from a saved file back to a workflow
============================================

Every file ImProcess writes carries a **provenance document**: the graph
of steps that made it (plugin ids and versions, parameters, ordered input
ports, ROI restrictions, the source's path and fingerprint) and an
artifact record naming the file itself. That is a workflow in all but
shape, and ``replay`` reshapes it — like Fiji's macro recorder, except
nothing had to be recording: the record is in the file.

.. code-block:: bash

   # what the file knows about itself
   python -m imswitch.improcess.workflows show-provenance results/cell_3_maxproj_blur.ome.tif

   # the workflow that made it, as YAML (print, or write with --out-workflow)
   python -m imswitch.improcess.workflows replay results/cell_3_maxproj_blur.ome.tif --out-workflow cell_3.yaml

   # make it again, verifying the source has not changed
   python -m imswitch.improcess.workflows replay results/cell_3_maxproj_blur.ome.tif --run --out replayed/

From Python:

.. code-block:: python

   from imswitch.improcess.workflows import workflow_from_file, bootstrap_registry, run

   registry = bootstrap_registry()
   replay = workflow_from_file("results/cell_3_maxproj_blur.ome.tif", registry=registry)
   for warning in replay.warnings:          # version drift, migrated params, streaming origin
       print(warning)
   with run(replay.workflow, registry=registry, out_dir="replayed", mode="replay") as report:
       print(report.receipts[0].files)

In the GUI, **Workflows → Export workflow of current result…** writes the same
workflow from the result in memory (no file needed), and **Workflows → Run
workflow…** runs a workflow file and adds its results to the reconstruction
list. Both see every installed plugin, built-in or drop-in, whatever the
setup file's ``processing`` block lists: that block chooses what the panels
offer at startup, and the GUI loads any built-in on demand, so an export must
describe what was actually run. When the chosen output folder already holds
files, the run asks whether saves may overwrite files of the same name.

Two batch forms run the same workflow file many times, each run reporting
and publishing on its own so one failure does not hide the rest:

* **Workflows → Run workflow on selected results…** applies the workflow's
  *processing* to every result selected in the reconstruction list. The
  workflow must have exactly one reconstruction step; that step is bound
  to each result in turn — it is not run, its source is not opened, and
  the steps after it run on the result as it is in the list, chaining
  onto the result's own provenance. This is how a recipe exported from
  one result is applied to the others. (In code: ``run(workflow,
  bindings={"rec": result})``; the runner accepts an in-memory result for
  any reconstruct, consolidate or process step, and ``report.bound`` lists
  the ports that were handed in rather than produced.)
* **Workflows → Run workflow over files…** runs a one-source workflow once per
  chosen recording, the GUI counterpart of ``run --input``.

A row that fails — a result a step refuses (an image handed to a
localization-only step), a processor that raises, a save that clashes —
is one failed row: it stops at that step, whatever it produced before
is still added to the list and labelled partial, and the next row runs.
Only cancelling stops the batch. The end-of-batch status names the
failed rows with their step and reason; the log has all of them. The
selection is not pre-screened: a result is refused at the step that
refuses it, exactly as on the command line, because acceptance can
depend on what the earlier steps produce.

What replay reproduces, and what it refuses
-------------------------------------------

Replay walks the graph backwards from the file's own node and emits one
step per node: sources with their recorded path, dataset and fingerprint;
reconstructions and consolidations with their parameters; processing steps
with their parameters, **ordered input ports** (so a channel split feeding
two branches and a merge comes back as exactly that) and their ROI
restriction; and finally a ``Save`` with a **parameterised** destination —
never the original path. Parameters recorded under an older
``params_version`` are migrated by the plugin; a newer one is refused.
Version drift (ImSwitch2, a plugin) and a streaming origin are warnings.

Replay refuses, listing every reason, when the graph contains a step that
cannot be run again:

* a node recorded **non-replayable**: a parameter that had no lossless
  form (an object the plugin's codec could not write down), an ROI
  restriction too large to keep and recorded by reference, a source that
  was never persisted (a RAM recording), a stream that did not complete,
  a layer imported from a napari plugin or an image taken back from Fiji
  (see the next subsection for how the GUI exports around these), or a
  localization table opened from another program's file (Picasso,
  ThunderSTORM, a mapped CSV) — that file is recorded as a fingerprinted
  source, so the provenance says exactly where the table came from, but no
  ImProcess step produced it;
* a plugin that is not installed;
* parameters recorded with a newer ``params_version`` than the installed
  plugin has.

In ``replay`` mode the run also verifies every source against the recorded
fingerprint (dataset, shape, dtype, size, modification time, attribute
digest, tiling manifest) and stops on a mismatch; ``--allow-drift`` turns
that into a warning, and the report then says it was a run, not a replay.

The source record also carries the recording's own metadata in full
(``attrs`` and what the container keeps beside them; see
:ref:`improcess-saved-result-contents`). Replay ignores it: it is neither a
parameter nor part of the fingerprint comparison, and an exported workflow
does not contain it.

Results with an interactive step (Fiji, napari plugins)
-------------------------------------------------------

An import from Fiji or from a napari plugin is a step done by hand, so it
cannot be run again, and a result made after one used to be impossible to
export. *Export workflow* and *Edit workflow* in the GUI now make the best
workflow they can instead (in Python:
``workflow_from_provenance(..., allow_inputs=True)``; the default and the
command line stay strict):

* everything that is not the interactive step becomes the workflow;
* what **fed** the step (the image sent to Fiji) is kept, and its last result
  gets a ``Save`` writing ``{out_dir}/{source_stem}_for_fiji{ext}`` (or
  ``_for_napari``), so running the workflow reproduces "the image you sent";
* the step itself becomes a ``source`` with **no path**, called ``from_fiji``
  or ``from_napari`` (``input`` when the origin was never recorded), that you
  bind when you run the workflow; the steps that came after it read from it;
* if the import was the last step there is nothing after it, and the workflow
  is the fed chain with its ``Save``;
* a message lists every step that was left out and which inputs to bind;
  they are also in the editor's notes and the log.

Only interactive steps are treated this way. A plugin that is not installed,
an ROI recorded by reference or parameters that cannot be replayed still
refuse the export, because those are a broken recipe.

Running such a workflow needs the input bound. A run that leaves it unbound is
refused before anything runs: *input 'from_fiji' is not bound; bind a file or
run it on a selected result*. Give the input a path in the editor (or ``--bind
from_fiji=edited.tif`` on the command line, or ``bindings={"from_fiji": ...}``
in Python, where an in-memory result is accepted too) and run it.

*Run workflow on selected results* is the natural way to use such a workflow
in the GUI: select the image that came back from Fiji (or napari) and run.
When the workflow has exactly one such input, each selected result fills it,
and only the part that continues from the input runs, together with anything
that part depends on: the branch that remakes what was sent to Fiji, and its
``_for_fiji`` save, are left out. A workflow with several such inputs is
refused with their names, and *over files* still needs a workflow with a
single source.

Files written before the graph existed carry only the linear
``processing_history`` (schema 0). Replay builds the best workflow it can —
an unbound source, a view-only reconstruction if none was recorded, the
processing steps with their (possibly summarised) parameters — and warns
about every gap. That is where the next section comes in.

.. _verify-and-report:

Checking a result: verify, report and the reproducibility dialog
-----------------------------------------------------------------

Replay turns a result back into its recipe; **verify** goes one step further
and runs that recipe here, on the recorded sources, then compares what comes
out with the pixels the result holds::

    python -m imswitch.improcess.workflows verify RESULT.h5
    python -m imswitch.improcess.workflows verify RESULT.h5 --rtol 1e-6 --json

The verdict is *identical* (bit for bit), *within-tolerance* (``--rtol`` of the
stored data's range, or ``--atol``; the largest difference is reported),
*different* or *unverifiable* (no provenance, a step done by hand, a source
that changed or is missing, a recipe that cannot be rerun -- with the reason);
the exit code is 0, 1 or 2, for a CI job or a data-management pipeline. Steps
that recorded digests (work handed to other software: ultrack, Fiji, napari
plugin functions, Python steps) are checked one by one, so a difference is
traced to the step where it starts. A Python step and a processor declared not
deterministic may legitimately give other pixels; the report names them, and
a *different* then says it is not necessarily a broken record. The comparison
needs nothing recorded beyond the graph: the file's own pixels are the
reference.

**report** writes what a methods section and a reviewer need::

    python -m imswitch.improcess.workflows report RESULT.h5               # methods text, software, citations
    python -m imswitch.improcess.workflows report RESULT.h5 --requirements > requirements.txt
    python -m imswitch.improcess.workflows report RESULT.h5 --json

One sentence per step with the parameters that were set, the software with
the versions recorded by the steps that used it, a ``pip`` requirements list
pinned to them (Python, Java and Fiji are listed as comments; two steps that
recorded different versions of one package are reported, not pinned), and the
citations of the software involved, each with a DOI. Steps done by hand or of
unrecorded origin are named, and the report says the result cannot be rebuilt
from its record.

In the GUI, **Workflows > Methods and reproducibility of current result…**
shows the same report for the selected result, with Copy and Save, and
*Check by rerunning* runs the verification in the background (on results in
memory too, saved or not).

Reconstructing a pipeline with an LLM
-------------------------------------

When ``replay`` refuses, or the file predates the graph, or the file was
written by another program, the record is still worth reading: it names
the steps and most of the settings, and a language model can turn it into a
workflow draft for you to check. Give it three things:

1. **the provenance** — ``python -m imswitch.improcess.workflows
   show-provenance FILE --json`` (or, in the GUI, select the result,
   right-click its *Provenance* group in the Metadata panel and choose
   **Copy subtree as JSON**; the panel is hidden by default, see
   :doc:`improcess`, "Metadata panel");
2. **the plugin catalogue** — ``python -m imswitch.improcess.workflows list
   --json``: every plugin id, its default parameters and its ports;
3. **this page**, which is the schema.

A prompt that works:

.. code-block:: text

   You are writing an ImSwitch2 ImProcess workflow file (YAML, schema 1) as
   described in the attached documentation page. Attached are (a) the
   provenance document of a result file and (b) the catalogue of installed
   plugins with their default parameters and output ports.

   Produce a workflow that reproduces the result:
   - one `source` step per recorded source (leave `path` unset if the
     recorded path is a temporary or in-memory location, and say so);
   - `reconstruct` / `consolidate` / `process` steps with the recorded
     parameters; only include parameters that differ from the catalogue
     defaults;
   - refer to multi-output steps by their ports (e.g. `split.C1`,
     `bg.background`) exactly as the provenance's input references do;
   - a final `save` step with fmt equal to the file's own format and the
     default path template;
   - a provenance node with op `map` or `fold` becomes one `map` / `fold`
     step: its recorded `body` (which reads the slice as `$item`, and in a
     fold the carried value as `$carry`), `over`, `output`, and for a fold
     `carry: {init, next}` (`init` is `$item` or the step at the node's
     input `init_input`).

   Where the provenance is incomplete (a node marked not replayable, a
   summarised parameter such as "<array shape=(512, 512)>", an unknown
   plugin), do not guess silently: add a `# TODO` comment on that step
   explaining what is missing and what a human must supply.

   Output only the YAML.

Validate the draft before trusting it:

.. code-block:: bash

   python -m imswitch.improcess.workflows validate draft.yaml

Validation reports unknown plugins, undeclared ports, unknown parameters
and wrong arity; what it cannot check is whether a guessed parameter value
is the one that was used, which is why summarised parameters must stay
marked.

Command-line reference
======================

``python -m imswitch.improcess.workflows [--no-user-plugins] COMMAND …``;
``--no-user-plugins`` goes before the command and leaves out the drop-in
plugins from the user plugins folder.

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Command
     - Options
   * - ``validate WORKFLOW``
     - Prints every issue that can be known before running, and notes
       (a control with no effect). ``--set NAME=VALUE`` (repeatable)
       validates the run those values would make.
   * - ``controls WORKFLOW``
     - Lists each control: its type, bounds or choices, unit, value,
       label, help and targets, and which targets are inactive and why.
       ``--json`` for the machine-readable form.
   * - ``list``
     - ``--json`` for the machine-readable catalogue: every plugin's id,
       version, defaults, ports and ``fields`` (each parameter's type,
       choices, bounds, unit and help).
   * - ``run WORKFLOW --out DIR``
     - ``--input PATH[::DATASET] …`` (one run per input, bound to the only
       source, or to the source named with ``--source ID``);
       ``--manifest CSV``; ``--bind SOURCE=PATH[::DATASET]`` (repeatable);
       ``--source-root DIR``; ``--overwrite``; ``--mode run|replay``
       (default ``run``); ``--allow-drift``; ``--hash-sources``;
       ``--verify-hash``; ``--summary NAME`` (the summary CSV inside
       ``--out``, default ``<workflow name>_summary.csv``);
       ``--set NAME=VALUE`` (repeatable, once per control; a control's value
       for every run, see :ref:`workflows-controls`).
   * - ``replay FILE``
     - ``--out-workflow PATH`` (``.yaml`` or ``.json``; default: print the
       YAML); ``--fmt FMT`` (format of the replayed save, default the
       file's own); ``--run`` with ``--out DIR``; ``--overwrite``;
       ``--allow-drift``; ``--verify-hash``.
   * - ``show-provenance FILE``
     - ``--json`` for the full document; ``--no-validate`` skips the
       graph's consistency check, to inspect a document that fails it.
       The text form names what a step looped over: ``[looped over T=2]``
       for an auto-indexed step, ``[map over T=12]`` or ``[fold over T=12,
       carry init=$item next=reg.out]`` for a loop step.

Where a path is relative to
---------------------------

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Path
     - Relative to
   * - ``--input``, ``--bind SOURCE=PATH``
     - looked for in this order, the first that exists: (1) the current
       directory; (2) the ImProcess data folder (Preferences > Default
       folders, ``dataFolder`` in ``improcess_options.json``); (3) the
       ImControl Recordings folder (Preferences > Recordings folder,
       ``recording.outputFolder`` in ``imcontrol_options.json``, default
       ``<user files>/recordings``; its per-day subfolder is not searched,
       write it in the path). The current directory wins when the file is in
       both places and nothing is printed; a file found in (2) or (3) is
       announced with one ``note:`` line. When it is found nowhere the run
       is refused and every path tried is listed.
   * - paths in a ``--manifest`` CSV
     - the CSV file's folder first, then as for ``--input``
   * - ``--manifest`` itself
     - as for ``--input``
   * - ``--out``, ``--summary``, ``--source-root``
     - the current directory (``--summary`` is inside ``--out``)
   * - ``path:`` of a source written in the workflow file
     - the workflow file's folder (or ``--source-root``), so a workflow and
       its data can move together
   * - ``run(..., bindings=...)``, ``run_over(...)`` in Python
     - ``source_root`` when given, else the current directory; the CLI makes
       its own paths absolute first, so it never depends on ``source_root``
       for them

Related documentation
=====================

* :doc:`improcess` — the ImProcess module, its plugins and result flow
* :doc:`improcess-napari-plugins` — sending results to napari plugins
* :doc:`scripting` — ImScripting; a script can run a workflow on the data
  it has just recorded
* :doc:`scripting-wfs-workflows` — scripting acquisition workflows on the
  microscope
