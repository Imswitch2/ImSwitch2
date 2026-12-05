"""The guide's walkthrough (docs/improcess-workflows.rst), end to end, on synthetic data.

    python examples/improcess_workflows/walkthrough.py [OUT_DIR]

Step 1: a recording -> view-only -> filter -> saved.
Step 2: a skewed light-sheet recording -> SNOUTY -> MoNaLISA (one reconstruction
        feeds the next) -> saved.
Step 4: the radius of step 1 as a control (the guide's two added lines, written here in
        Python), set for one run.
Step 5: read the saved file back: the steps that made it, and the settings the
        recording had (a laser power, the scan step sizes), although the recording
        is no longer needed.

The YAML files next to it are the ones in the guide.
"""

import sys
import tempfile
from pathlib import Path

import numpy as np

from imswitch.improcess.model.provenance import source_metadata
from imswitch.improcess.model.provenance_io import read_provenance
from imswitch.improcess.workflows import Control, Workflow, bootstrap_registry, run, validate

HERE = Path(__file__).resolve().parent


def _run(name, recording, out_dir, registry, controls=None):
    workflow = Workflow.load(HERE / f"{name}.yaml")
    if controls:       # step 4: the guide's file is step 1's with these lines added
        workflow.controls = [Control(key, [f"blur.{key}"]) for key in controls]
    problems = validate(workflow, registry)
    if problems:
        raise SystemExit("; ".join(f"{issue.step}: {issue.message}" for issue in problems))
    with run(workflow, registry=registry, bindings={"raw": str(recording)}, out_dir=out_dir,
             controls=controls) as report:
        return report.receipts[0].primary


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    from _synthetic import RECORDING_ATTRS, write_snouty_stack, write_synthetic_recording

    root = Path(argv[0]) if argv else Path(tempfile.mkdtemp(prefix="improcess_walkthrough_"))
    cell = write_synthetic_recording(root / "cell.h5", attrs=RECORDING_ATTRS)
    lapse, _ = write_snouty_stack(root / "lapse.h5", attrs=RECORDING_ATTRS)
    registry = bootstrap_registry()
    results = root / "results"

    saved = _run("walkthrough_blur", cell, results, registry)
    steps = [node.get("plugin_id") for node in read_provenance(saved).graph["nodes"].values() if node.get("plugin_id")]
    print(f"step 1: {saved.name}, made by {' -> '.join(steps)}")

    chained = _run("walkthrough_chain", lapse, results, registry)
    steps = [node.get("plugin_id") for node in read_provenance(chained).graph["nodes"].values() if node.get("plugin_id")]
    print(f"step 2: {chained.name}, made by {' -> '.join(steps)}")

    sharper = _run("walkthrough_blur", cell, root / "results-r3", registry, controls={"radius": 3.0})
    radius = [node["params"]["radius"] for node in read_provenance(sharper).graph["nodes"].values()
              if node.get("plugin_id") == "filter" and "params" in node]
    print(f"step 4: {sharper.name}, filter radius {radius[0] if radius else 'recorded in the provenance'}")

    # Step 5: the settings of the original recording, read from the saved file.
    recordings = source_metadata(read_provenance(chained)).values()
    original = max(recordings, key=lambda entry: len(entry.get("via", [])))
    print("step 5: the recording was", Path(original["path"]).name)
    print("        laser 488:", original["attrs"]["Laser:488:Value"], "| scan step sizes:",
          original["attrs"]["ScanStage:axis_step_size"].tolist())
    ok = (original["attrs"]["Laser:488:Value"] == RECORDING_ATTRS["Laser:488:Value"]
          and np.allclose(original["attrs"]["ScanStage:axis_step_size"], RECORDING_ATTRS["ScanStage:axis_step_size"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    sys.exit(main())
