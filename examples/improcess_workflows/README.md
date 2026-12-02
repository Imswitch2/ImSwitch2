# Example ImProcess workflows

A workflow is an ordered list of steps (sources, reconstructions, processing
steps, saves) that runs **without the GUI** through the same code paths the
GUI uses, so its results carry the same provenance and the same save
receipts. The guide is `docs/improcess-workflows.rst`.

| File | Shows | Runs on synthetic data? |
|---|---|---|
| `walkthrough.py`, `walkthrough_blur.yaml`, `walkthrough_chain.yaml` | The guide's walkthrough end to end: one reconstruction and one processing step saved; SNOUTY → MoNaLISA chained; the blur radius as a control; the saved file read back, with the laser power and scan step sizes of the original recording. The YAML files are the guide's (a test keeps them equal); the control of step 4 is added in the script, since the examples folder holds schema 1 files. | yes (no arguments) |
| `batch_view_only_project_save.py` / `.yaml` | A folder of recordings → max projection → blur → OME-TIFF, one row per file in a summary CSV. | yes (no arguments) |
| `split_process_merge_diamond.py` / `.yaml` | Split a stack, process each slice with different settings, merge; refers to the split's slices by port (`split.C0`). | yes (no arguments) |
| `python_step_interleave.yaml` | A Python step: three slices at a time alternate between two outputs (`split.a`, `split.b`); one is filtered, both are saved. The code is written in block style (`code: |`), so the file reads like a script. | yes (`--input` the synthetic recording) |
| `python_step_normalize_frames.yaml` | A Python step: Divide every plane by its own median (lamp flicker, bleaching). Derived from the snippet of the same name. | yes (`--input` a synthetic recording, see the file header) |
| `python_step_temporal_bin.yaml` | A Python step: Average every 4 frames into one; the frame spacing is stretched to match. Derived from the snippet of the same name. | yes (`--input` a synthetic recording, see the file header) |
| `python_step_best_focus.yaml` | A Python step: Pick the sharpest plane of a focus stack; a second output is every plane's sharpness, a curve saved as CSV. Derived from the snippet of the same name. | yes (`--input` a synthetic recording, see the file header) |
| `python_step_signal_trace.yaml` | A Python step: Follow the bright signal through a recording; two curves per frame, its level relative to the first frame and its area, saved as CSV. Derived from the snippet of the same name. | yes (`--input` a synthetic recording, see the file header) |
| `python_step_snake_mosaic.yaml` | A Python step: Assemble a serpentine tile scan (3 × 4) into one image. Derived from the snippet of the same name. | yes (`--input` a synthetic recording, see the file header) |
| `python_step_ratio_mask.yaml` | A Python step: Ratio of two channels, left empty where the denominator is dim; also saves the mask of pixels used. Derived from the snippet of the same name. | yes (`--input` a synthetic recording, see the file header) |
| `python_step_despeckle.yaml` | A Python step: Replace only hot pixels by the local median; every other pixel is untouched. Derived from the snippet of the same name. | yes (`--input` a synthetic recording, see the file header) |
| `python_step_autocrop.yaml` | A Python step: Crop to the bright region plus a margin; each file in a batch gets its own crop. Derived from the snippet of the same name. | yes (`--input` a synthetic recording, see the file header) |
| `python_step_crosstalk.yaml` | A Python step: Remove channel bleed-through with a measured mixing matrix. Derived from the snippet of the same name. | yes (`--input` a synthetic recording, see the file header) |
| `monalisa_reconstruct_chain.yaml` | MoNaLISA reconstruction → background subtraction → Z projection, two saves. Scan geometry comes from the recording's attributes. | needs a MoNaLISA recording |
| `snouty_side_by_side_timelapse.py` / `.yaml` | A SNOUTY time-lapse filed as one 3D array (timepoints side by side along X): Python reshape to `(T, Z, Y, X)` → SNOUTY deskew → crop → MoNaLISA. Reconstructors chained on results; each one runs once per T by itself (auto-indexing). | yes (no arguments) |
| `snouty_side_by_side_timelapse_map.yaml` | The same chain as a `map` over T: deskew → crop → MoNaLISA run as a group, one timepoint at a time. | yes (via the script above) |
| `tiling_timelapse_mosaic.py` / `.yaml` | A timelapse of tilings (the Timelapse panel's tiling kind) → one `T, Y, X` stack on one common canvas, with a shared tile layout and per-timepoint drift. Bind the source to `timelapse.json` or any tiling folder inside it. | yes (no arguments) |
| `series_all_timepoints.yaml` | Any reconstructor over a timelapse recorded one file per timepoint: bind one timepoint, set `_series: all`, get a stack along T. | needs a lapse recording |
| `drift_fold_vs_map.py`, `drift_running_reference_fold.yaml`, `drift_against_first_frame_map.yaml` | A drifting time-lapse whose sample changes as it goes, registered with existing processors (Stack/Combine → Drift Correction → Projection): as a `map` against frame 0, which loses track once the sample no longer looks like frame 0, and as a `fold` against the previous registered frame (`$carry`), which follows it. The script prints the drift each recovered next to the true one. | yes (no arguments) |
| `consolidate_two_sources.yaml` | Two reconstructions consolidated into one, bound from a two-column manifest. | needs MoNaLISA recordings |
| `_synthetic.py` | Writes the synthetic recordings the runnable examples use. | — |

The `python_step_<recipe>.yaml` files are generated from the snippets in
`imswitch/_data/user_defaults/improcess_snippets/`, which ImSwitch also installs
into `~/ImSwitchConfig/improcess_snippets` so that **Load snippet…** in the Python
step panel lists them. Edit the snippet, then run
`python tools/make_python_recipe_workflows.py`; a test fails if they disagree.
Each file's header says why a script does the job and how to try it.
A one-dimensional output is a curve: the files that make one save it with `fmt: csv`
(a curve cannot be written as TIFF) and the GUI draws it in the Graph panel.

## Run

```bash
# a script
python examples/improcess_workflows/batch_view_only_project_save.py

# a workflow file, over a folder
python -m imswitch.improcess.workflows run \
    examples/improcess_workflows/batch_view_only_project_save.yaml \
    --input recordings/*.h5 --out results/

# check a file against the installed plugins, list plugins and their defaults
python -m imswitch.improcess.workflows validate my_workflow.yaml
python -m imswitch.improcess.workflows list
```

Parameters not given in a step keep the plugin's widget defaults; `list`
prints them. Outputs are never overwritten unless `--overwrite` is passed.

## From the GUI

**File → Export workflow of current result…** writes the steps behind the
selected result as a workflow file. **Run workflow…** runs a file on the
recording it names; **Run workflow on selected results…** applies a file's
processing steps to every result selected in the list (its reconstruction
step stands in for each result); **Run workflow over files…** is the GUI
form of `run --input`. Each run reports on its own, so one bad input does
not stop the rest.
