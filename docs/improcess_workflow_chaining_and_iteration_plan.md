# ImProcess workflows: chaining reconstructors and iterating over axes

Status: plan, branch `feat/improcess-chaining-iteration` (off `dev`)

## Motivation

A real SNOUTY dataset could not be processed by any workflow:

- The file is one 3D array that holds a whole time-lapse of skewed raw data,
  the timepoints placed **next to each other along a camera axis** (not along
  the plane axis, where `n_timepoints` would already split them).
- A Python step can reshape it into a proper `(T, Z, Y, X)` skewed stack, but
  to run a Python step the data first has to go through `view_only`, and the
  SNOUTY deskew reconstructor then refuses it: a reconstruction's input must
  be a `Source` step (`imcommon/model/workflow/steps.py::validate`,
  "a reconstruction's input must be a source step"; the runner does
  `report.result(step.inputs[0])` and hands it to `plugin.process` as a raw
  `DataObj`).
- After deskewing each timepoint, a MoNaLISA reconstruction should run on the
  deskewed output, probably with a crop step in between. That is a second
  reconstructor in the same chain, which is impossible today.
- There is no way to say "do this per timepoint". The only control flow is
  the smart-pipeline `Gate` (yes/no).

The target workflow:

```
source -> view_only -> python(reshape -> T,Z,Y,X, skewed attrs)
       -> snouty (per T) -> crop (python or processor) -> monalisa (per T) -> save
```

## Design principles

1. **Check the data, not where it came from.** Whether a reconstructor can
   take an input is decided by the input's axes, kind and attrs, never by
   whether it is a raw `Source`. Provenance records the history; it does not
   gate it.
2. **Auto-indexing (LabVIEW-style).** A plugin declares the dimensions it
   works on (its *core dims*). Any extra leading axes on the input (T, C,
   position, ...) are looped over by the runner, and the outputs are stacked
   with those axes kept in front. Most "loops" never need to be written.
3. **Explicit iteration stays a DAG.** For what auto-indexing cannot express,
   a `map` step (a sub-workflow run once per index) and later a `fold` step
   (carried state, like a LabVIEW shift register). No open-ended while-loops:
   every run must stay replayable and fully described by its provenance.
4. **Opt-in, nothing existing changes behaviour.** A plugin that declares no
   core dims behaves exactly as today. Existing workflow files load and run
   unchanged (schema bump only if a new step kind is used).

## Phase 0: baseline

- Branch `feat/improcess-chaining-iteration` from `dev`.
- Run the improcess workflow, runner, snouty, python-step and monalisa test
  modules and record the baseline (pass/fail/skip) in the PR description, so
  regressions are distinguishable from pre-existing failures.

## Phase 1: any image result can feed a reconstructor

Goal: `Reconstruct.inputs[0]` may reference a `Source` **or** any step port
whose result is an image.

- **Bridge `ProcessingResult` -> `DataObj`.** Add one function (e.g.
  `improcess/model/result_source.py::data_obj_from_result(result)`) that
  builds a `DataObj` backed by the result's array (in-memory container,
  see `model/image_sources.open_memory_container`, or a lazy array source
  when the result is lazy), carrying:
  - `axis_labels` (declared), axis scales/units;
  - the result's attrs/metadata, including any acquisition layout and
    SNOUTY geometry, so `recorded_snouty_geometry` and
    `acquisition_layout` keep working where the attrs are present;
  - a provenance link to the parent result, so the reconstruction's
    provenance graph contains the full upstream chain (not a fresh "source").
  Make sure `fingerprint_of` / `checkAndLoadData` / `checkAndUnloadData` work
  on it (no file path).
- **Runner** (`improcess/workflows/runner.py`, `Reconstruct` branch): if the
  input is not a `DataObj`, convert with the bridge before
  `prepare_params` / `run_reconstruction`.
- **Validation** (`imcommon/model/workflow/steps.py::validate`): replace
  "input must be a source step" with "input must be a source or produce an
  image" using `declared_kinds`. Keep "exactly one input".
- **Bindings**: relax the `run()` check that forbids binding a Source that
  feeds a reconstruction only where it is now redundant; keep the message for
  sources without data.
- **Find and remove the "already reconstructed" rejection** in the GUI path
  (`ReconstructorManagerController`, `ReconstructionViewController`, the
  workflow editor's port/connection rules): a user must be able to pick a
  result (including a `view_only` result or a Python-step output) as the
  input of a reconstructor, both interactively and in the workflow editor.
- **Consolidate** is unchanged.

Tests: workflow `source -> view_only -> python -> snouty` validates and runs
on synthetic data; provenance of the snouty result contains the python step;
replay of that workflow reproduces it.

## Phase 2: declared input contracts and metadata propagation

- **Reconstructor contract** (`reconstructors/base.py`), all optional:
  - `core_dims_in: tuple[str, ...] | None`, e.g. SNOUTY `("Z", "Y", "X")`
    (planes, cam_y, cam_x), MoNaLISA whatever one reconstruction consumes.
  - `core_dims_out: tuple[str, ...] | None`.
  - `required_attrs: tuple[str, ...]` (e.g. SNOUTY geometry keys when not
    given as params).
  - `check_input(data_obj, params) -> list[Issue]`: default implementation
    checks the above; plugins may extend. Used by validation (static, from
    declared kinds/axes where known) and by the runner before running.
- **Processors** get the same optional `core_dims_in/out` (the base class
  already has `accepts`; extend, do not replace).
- **Python step**: `make_result(..., attrs=None, inherit_attrs=True)` so a
  script can declare axes **and** pass through or set metadata (skew angle,
  scan step, pixel sizes, a `geometry: skewed|deskewed` marker). Default:
  inherit the first input's attrs, so a reshape keeps the SNOUTY geometry.
  Document this in the Python-step help/snippets.
- **SNOUTY**: accept `(T, Z, Y, X)` input directly in addition to the current
  3D + `n_timepoints` layout (see Phase 3; with core dims declared, the
  runner does the T loop). Set `geometry: deskewed` (and voxel sizes) on its
  output attrs. Keep the legacy path for 3D raw input bit-identical.
- **MoNaLISA / MoNaLISA lattice**: declare core dims; read pixel sizes from
  attrs when present.

Tests: a wrong-shaped input gives a clear `Issue` at validate time when the
kind/axes are known, else a clear error before any pixels are processed.

## Phase 3: auto-indexing over extra axes

In the runner, for `Reconstruct` and `Process` steps whose plugin declares
`core_dims_in`:

- `loop_dims = [ax for ax in input.axis_labels if ax not in core_dims_in]`
  (must be leading axes; if not, transpose a view or error clearly).
- If `loop_dims` is empty: run as today.
- Otherwise iterate over `np.ndindex(*loop_shape)`: slice the input (lazy
  where the source is lazy), build the per-slice `DataObj`/result with the
  core axes and inherited attrs, run the plugin, collect outputs, stack to
  `loop_shape + core_out_shape`, result `axis_labels = loop_dims +
  core_dims_out`. Outputs of differing shape across iterations are an error
  with the offending index named.
- Respect `cancel()` and `progress()` per iteration; report
  `step_id [t=3/120]` in progress text.
- Memory: if the stacked output would exceed a threshold (reuse the
  existing resource-estimate machinery), write iterations into a temporary
  zarr store and return a lazy result instead of holding everything in RAM.
  First version may be in-memory only with a clear TODO and a size guard.
- Provenance: one node for the step with `iterated_over: {"T": n}` (axis ->
  length) and the per-iteration params if they differ (they don't, yet);
  never one node per iteration.
- Step-level opt-out: `params: {_iterate: false}` (reserved key, never
  passed to the plugin), for plugins that want the whole stack.
- The same machinery must be usable from the GUI's interactive reconstruct /
  process paths (call one shared helper, do not duplicate it in the runner).

Tests: snouty on `(T, Z, Y, X)` equals per-timepoint snouty stacked;
a processor with core dims `("Y","X")` on `(T, C, Y, X)` loops T*C times;
cancel mid-loop leaves no half result; provenance has `iterated_over`.

## Phase 4: `map` step (explicit sub-workflow per index)

For chains that should stream frame by frame (huge intermediates) or need a
group of steps applied per index.

```yaml
- step: map
  id: per_t
  input: reshape.out
  over: T
  body:
    - {step: reconstruct, id: deskew, reconstructor: snouty, inputs: [$item]}
    - {step: process, id: crop, processor: python, inputs: [deskew.out], params: {...}}
    - {step: reconstruct, id: mona, reconstructor: monalisa, inputs: [crop.out]}
  output: mona.out
```

- Register via `register_step_type("map", Map, run=run_map)`; `$item` is the
  per-index slice. Body steps may also reference outer results (broadcast).
- Body is validated as a sub-workflow; `Save` is not allowed inside the body
  in v1.
- Runner: for each index, run the body with the slice bound, stack the
  `output` along `over`; same progress/cancel/provenance rules as Phase 3
  (provenance records the body once plus `iterated_over`).
- Workflow editor: render a `map` step as a group node with its body; at
  minimum it must load, display, save and round-trip such a workflow without
  losing the body. Full drag-into-group editing may be a follow-up if large.
- `fold` (carried state between iterations, e.g. drift reference, a crop box
  chosen on frame 0): `carry:` initial value, body produces next carry.
  Implemented; see "Phase 4b: fold" in the implementation notes.

## Phase 5: end-to-end example and docs

- `examples/improcess_workflows/snouty_side_by_side_timelapse.yaml` plus a
  generator for a small synthetic dataset (timepoints side by side along X).
  The example: source -> view_only -> python reshape -> snouty (auto-indexed
  over T) -> crop -> monalisa (auto-indexed) -> save. If MoNaLISA cannot
  meaningfully run on synthetic deskewed data, use a minimal configuration
  that exercises the plumbing and say so in the example.
- A second version of the same example using `map`.
- Update `docs/improcess-workflows.rst`: chaining reconstructors, core dims
  and auto-indexing, `map`/`fold`, Python-step `attrs`.

## Out of scope

- Unbounded loops / while-until-converged at the workflow level (belongs
  inside a single plugin).
- Parallel execution across iterations (design so it can be added: the
  per-iteration call must not depend on shared mutable state).

## Risks

- `DataObj` assumes a file in places (paths, fingerprints, live sources):
  the bridge must be tested against every reconstructor's `prepare_params`.
- Reconstructors that already split timepoints internally (SNOUTY
  `n_timepoints`, time_lapse) must not be double-looped: with a declared T
  loop, internal `n_timepoints` must be 1, enforced with a clear error.
- Provenance replay must reproduce auto-indexed and mapped steps exactly.

## Implementation notes

### Phase 0: baseline

The branch was first cut from `dev` and then, on the maintainer's
instruction, rebased onto `main` (`dev` is a one-way integration branch; this
branch must carry no dev-only commits). The baseline below is the one on
`main` (`5c090c56`, plus the plan commit), `QT_QPA_PLATFORM=offscreen`,
Python 3.13, over the 55 test modules that exist there among
`test_workflow*.py`, `test_snouty*.py`, `test_python_step*.py`,
`test_monalisa*.py`, `test_provenance_graph.py` and
`test_reconstruction_provenance_paths.py`:

**9 failed, 1156 passed, 4 skipped.** All 9 failures are pre-existing:
`test_snouty.py` (`TestSnoutyMetadata` x5, `TestSnoutyParamsWidget` x2,
`TestSnoutyWidgetPrefill` x2), each `TypeError: not all arguments converted
during string formatting` from the SNOUTY attribute readers' debug logging.

(For the record, the same modules on `dev` gave 21 failed / 1192 passed /
4 skipped; the 12 extra failures there are MoNaLISA tests and the shipped
`monalisa_reconstruct_chain.yaml` example, both dev-only states.)

#### Differences between `dev` and `main` that shaped the implementation

- `main` has no step-type registry (`register_step_type`), no schema 2
  (controls/bypass) and no `imcommon.model.workflow`: the schema lives in
  `improcess/workflows/steps.py` and the editor model in
  `improcess/model/workfloweditor/`. `map`/`fold` are therefore built-in step
  kinds on this branch (see Phase 4).
- `main`'s runner refuses binding a `Source` to an in-memory result outright;
  that refusal is kept (see Phase 1).

### Phase 1: any image result feeds a reconstructor

As planned. `model/result_source.py::data_obj_from_result` (a `ResultDataObj`,
no copy, lazy stays lazy) is applied by the runner and by
`reconstructors/run.run_reconstruction`, so the GUI paths get it too.
`ProcessingResult.attrs` carries source-style attributes on; view-only
results keep their recording's. GUI: **Image → Use as reconstruction input**
lists selected image results in the data list. Deviation: binding a `Source`
to an in-memory result stays refused (main's rule); bind the reconstruction
instead.

### Phase 2: input contracts

As planned, with two refinements: core dims are the *trailing* axes one call
consumes, an entry may be `A|B` (alternatives) or `*` (any label), matched
case-insensitively and only checked when there are extra axes; and
`Reconstructor.params_from_attrs()` fills defaults (pixel size) from attrs.
SNOUTY: `(Z|Frame|Plane, Y, X)`, output `geometry: deskewed` with voxel size,
`n_timepoints != 1` refused when a T axis is already in front. MoNaLISA and
MoNaLISA lattice: `(*, Y, X)`.

### Phase 3: auto-indexing

`model/iteration.py`, used by `run_reconstruction` and `processors/run.run_batch`
(runner and GUI share it). Output stacking: a loop axis fills a length-1
output axis of the same name (MoNaLISA's own T); otherwise loop axes go in
front and a clashing label gets `_loop`. **Not done:** spilling large stacked
outputs to a temporary zarr store; there is a memory guard after the first
index instead (follow-up).

### Phase 4: map and fold

`main` has no step-type registry, so `map`/`fold` are built-in kinds in
`workflows/steps.py`; the runner is `workflows/mapping.py`, which runs each
index through `runner.run` itself with the slice and broadcast results bound
to stand-in steps (same checks and provenance as any workflow). Provenance:
one `map` node (new op in `OPS`) with the body as written, `iterated_over`
and `broadcast` (where the body's outer reads sit in the node's inputs);
replay rebuilds the map and points broadcast reads at the replayed steps.
`declared_kinds` of a map is its body output's kind. `fold` runs (see
"Phase 4b: fold" below).

Editor (minimum from the plan): a map is one node titled "Map over T" with
the chain it runs; its body survives save, rename reaches into it, deleting
its input leaves a map that loads and is reported. **Follow-up:** editing
the body on the canvas (group node), adding a map from the palette.

### Phase 4b: fold

The loop of a map with one more binding, `$carry`, so it shares the map's
code path: `workflows/mapping.run_loop` runs both (`run_map` is its `out`
port), with the same slicing, stacker, naming and common-attrs rules, memory
guard, progress text (`per_t [T=3/120]`) and cancel between indices (no half
result). A fold's indices run strictly in order; after each one the value of
`carry.next` is checked and becomes `$carry` for the next.

What was decided, and why:

- **The first index.** `carry.init` is required and is either `$item` (the
  first slice itself: a running reference starts with frame 0 registered to
  itself) or a reference to an earlier step (a result made before the loop).
  The designed `init: null` ("`$carry` is nothing at the first index") was
  dropped: a reconstructor and most processors require every input they
  are wired to, so a step reading `$carry` would have run with a different
  arity at the first index, or needed a special case in its code. A file
  with `init: null` (or no `init`) still loads -- tolerant where it is free
  -- and `validate` says what to write instead. `carry.next` is a body port,
  or `$carry` to keep the value unchanged (`init: $item, next: $carry` is
  "decided on the first index, kept for all"); `$item` is refused there.
- **What may be carried.** Any result kind a port can make (image, labels,
  points, table, value). One kind throughout: `init`'s kind must be what
  `next` makes and every body step reading `$carry` must accept it, checked
  by `validate` where the kinds are declared and by the run after each index
  otherwise. An image or labels keeps its shape (a change stops the run with
  the index and both shapes); points, tables and values may change length.
  The Python step reads images, labels and composites only, so a number a
  Python step should read is carried as an image (unchanged: widening the
  Python step's input kinds is a separate decision).
- **The carry port.** A fold has two ports, `out` (the stack) and `carry`
  (the last value of `next`): a final background estimate is the point of a
  running estimate. Both carry the same provenance node; `validate`, the
  editor's ports and cables, Save and replay all know it. `declared_kinds`
  holds a per-port entry `"<fold>.carry"`, read wherever a reference's kind
  is looked up.
- **Nesting.** Maps and folds do not nest (refused at validation, with the
  alternatives in the message); a body step still auto-indexes over the axes
  its slice has.
- **Provenance.** One `fold` node (new op), recorded as a map's plus
  `carry: {init, next}`; an outer `init` is also the node's last input, at
  `carry.init_input`, so the graph links to it and replay re-points it.
  Replay rebuilds the fold and reproduces it bit for bit; an unreplayable
  body step makes the fold unreplayable, as for a map.
- **Shared rules.** No bypass on a fold or its body, no control on either,
  no Save in a body, no `$item`/`$carry` into a file-reading reconstructor;
  a fold reading a bypassed step (input, body read, `carry.init`) reads what
  it passes through.
- **Editor.** One node, "Fold over T", with the chain, its output and what
  it carries (`carries frame → $carry, first the first slice`), two output
  ports and an input labelled `carry.init`; rename reaches the body and
  `carry.init`, deleting what it reads leaves the node with the issue. A
  map's or fold's whole definition is part of its run fingerprint, so a
  changed body or carry is re-run. Body editing on the canvas remains a
  follow-up, as for a map.

Example: `examples/improcess_workflows/drift_fold_vs_map.py` registers a
synthetic drifting, changing stack with existing processors (Stack/Combine,
Drift Correction, Projection) as a map against frame 0 and as a fold against
the previous registered frame, and checks the recovered drift (the fold to
0.05 px; the map loses the last frame). Guide: "Loops: auto-indexing, map
and fold" in `docs/improcess-workflows.rst`, with three fold snippets that
`test_workflow_fold.py` runs.

### Phase 5: example and docs

`examples/improcess_workflows/snouty_side_by_side_timelapse{.py,.yaml,_map.yaml}`
plus `_synthetic.write_side_by_side_snouty`: reshape → SNOUTY → crop →
MoNaLISA, auto-indexed and as a map; the script checks both agree and is run
by `test_workflow_examples.py`. MoNaLISA runs there on synthetic data with a
manual lattice and an explicit 4×4 scan, which exercises the plumbing, not
the physics: a real recording needs its own scan and lattice. Guide:
"Chaining reconstructors" and "Loops: auto-indexing, map and fold" in
`docs/improcess-workflows.rst`.

### Verification

- The Phase 0 module set (now 57 modules, the new test files included):
  **9 failed, 1196 passed, 4 skipped**, the same 9 pre-existing SNOUTY
  logging failures as the baseline.
- The whole `imswitch/improcess/_test` suite, `main` vs this branch: 10
  failures on `main`, the same 10 on the branch and no others
  (main: 4434 passed; branch: 4503 passed).

### Bringing it onto `dev`

A trial merge into `dev` conflicts in `workflows/steps.py`, `runner.py`,
`workflows/__init__.py`, `model/provenance.py`, the editor's `document.py`,
`nodes.py` and `canvas/quickadd.py`, `processors/run.py`, the Python step's
`context.py` and `processor.py`, and `test_python_step.py`. (A further 8
conflicts, in imcontrol, the changelog and `test_monalisa_live_session.py`,
come from `main` itself and occur when merging `main` alone into `dev`.)
The main one is structural: on `dev` the workflow schema lives in
`imcommon/model/workflow/steps.py` with a step-type registry, so `Map`/`Fold`
move there and register with `register_step_type("map", Map, run=run_map)`
instead of being built-in kinds; the runner's `Map` branch then goes away.

## Review before merging (sanity check)

A second pass over the finished branch, aimed at three questions: is the
provenance intact, do all reconstructors behave the same way, and is the
contract clear for reconstructors written later. Findings and what was done:

### Reconstructor contract

| Finding | Fix |
|---|---|
| Only 3 of 12 reconstructors declared core dims; the other 9 behaved "as before" by omission, so the rule depended on who had touched which plugin. | Every built-in now declares `core_dims_in`: a tuple of axes, or `WHOLE_INPUT` (one call, never looped). `None` now means *undeclared* and is tolerated only for third-party plugins. |
| File-reading reconstructors (tiling, time-lapse, polarisation map, widefield-STARSS) accepted a result cable and then failed deep inside with unrelated errors (no path, no manifest). | `reads_recording_file = True`; `check_input`, workflow validation (including a map's `$item`), the editor's cables and its quick-add all refuse a result with one shared message (`recording_file_refusal`). |
| BeadRec folds every leading axis into one frame list itself (scan axes, not time); looping it over its first axis would have produced garbage silently. | `WHOLE_INPUT`; documented why. |
| A raw file that names no axes gets labels guessed from its rank; a 4D raw file would have been looped over a guessed "T". | Only declared labels start a loop (`iteration.plan(..., labels_declared=...)`); guessed ones hand the input over whole, as before. |
| SNOUTY projections did not loop while SNOUTY deskew did; MoNaLISA legacy did not while MoNaLISA did. | Same declarations within each family; SNOUTY's `n_timepoints` check is shared by both SNOUTY plugins. |

`test_reconstructor_contract.py` runs over the whole registry (42 checks):
every reconstructor declares; file readers refuse results the same way in
all four places; every looping one loops over a declared leading axis,
passes its own rank unchanged and honours `_iterate: false`; guessed labels
never loop; `WHOLE_INPUT` never loops; an undeclared third-party plugin
still runs once with one node; and no production code calls `process()`
around `run_reconstruction`.

### Provenance

| Finding | Fix |
|---|---|
| A `map` node recorded its body as written but not the body steps' plugin versions or encoded parameters, which every standalone step records -- and which decide whether a step is replayable. | `body_steps`: each body step's own node (plugin, version, params version, codec-encoded params, replayable). An unreplayable body step makes the map unreplayable with its reason; replay refuses it like any other. Parameters that differ between indices are recorded (`body_params_by_index`). |
| A stacked result took the first slice's name, so a downstream step's input label read `… [T=1/2]` -- as if only timepoint 1 had been used. | Stacked results are named after their input. |
| A stacked result copied the first index's attributes; one that differed per index would have been passed on as if it held for the whole stack (and read downstream as a parameter default). | Only attributes every index agrees on are kept (`iteration.common_attrs`), for the generic stacker and SNOUTY's. |

Checked and found sound: one node per looped step with `iterated_over`;
`iterate: false` recorded and replayed; a bridged input links to its
parent's output and carries the whole upstream graph; the GUI path and the
runner record the same node (both go through `run_reconstruction`).

`test_provenance_chaining_integrity.py` checks end to end on the SNOUTY
example: the chain from the source fingerprint through every step, all
references resolving, `validate_graph` passing; the graph read back from
OME-TIFF and HDF5 equal to the one in memory; bit-for-bit replay of the
chained, auto-indexed and mapped results; GUI-path/runner parity; the map's
body record; an unreplayable body step refused at replay.

### Known limitations (documented, not fixed)

- A stacked output is held in memory (a guard checks after the first index);
  spilling to a temporary zarr store is a follow-up.
- A looped MoNaLISA run returns a generic image result, not
  `MonalisaProcessingResult` (no `stack_results` override yet); the pixels
  and provenance are complete, MoNaLISA's own result views are not.
- Auto-indexed steps prepare parameters once from the whole input; a map
  prepares them per index. Both are recorded as used.
- Live streaming sessions are unchanged: they reconstruct raw frames as they
  arrive and are not auto-indexed.
- A map's or fold's body is edited in the file, not on the canvas.
