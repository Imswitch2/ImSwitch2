"""Drift correction of a changing sample: a map against frame 0, and a fold.

A synthetic time-lapse drifts by a known sub-pixel step per frame while its
content slowly turns into something else. Both workflows register every frame
with the same three existing processors (Stack/Combine the reference and the
frame, Drift Correction, Projection to take the frame out again):

* ``drift_against_first_frame_map.yaml`` -- a **map**: every index is
  independent, so the reference is frame 0 for all of them;
* ``drift_running_reference_fold.yaml`` -- a **fold**: each frame is
  registered to the frame before it as already registered, which the fold
  hands on to the next index as ``$carry``.

The drift each one recovered is measured from its output and compared with
the true drift. The map is right while the sample still looks like frame 0
and loses track at the end; the fold follows it throughout.

    python examples/improcess_workflows/drift_fold_vs_map.py [STACK.h5] [OUT_DIR]

A stack given on the command line has no known drift: only what each
workflow recovered is printed.
"""

import sys
import tempfile
from pathlib import Path

import numpy as np

from imswitch.improcess.model.provenance import output_node
from imswitch.improcess.workflows import Workflow, bootstrap_registry, run, validate

HERE = Path(__file__).resolve().parent

#: Largest error, in pixels, the fold may leave on the synthetic stack.
TOLERANCE = 0.25


def recovered_drift(raw: np.ndarray, registered: np.ndarray) -> np.ndarray:
    """How far each frame was moved to register it, as the drift (Y, X) it undid."""
    from skimage.registration import phase_cross_correlation

    return np.array([-phase_cross_correlation(registered[t], raw[t], upsample_factor=20)[0]
                     for t in range(raw.shape[0])])


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    truth = None
    if argv:
        stack, out_dir = Path(argv[0]), Path(argv[1] if len(argv) > 1 else "results")
    else:
        root = Path(tempfile.mkdtemp(prefix="improcess_drift_"))
        from _synthetic import write_drifting_stack

        stack, truth = write_drifting_stack(root / "drifting.h5")
        out_dir = root / "results"

    registry = bootstrap_registry()
    found = {}
    for name in ("drift_against_first_frame_map", "drift_running_reference_fold"):
        workflow = Workflow.load(HERE / f"{name}.yaml")
        problems = validate(workflow, registry)
        if problems:
            for issue in problems:
                print(f"{name}: {issue.step}: {issue.message}")
            return 1
        with run(workflow, registry=registry, bindings={"raw": str(stack)}, out_dir=out_dir) as report:
            raw = np.asarray(report.result("view").data)
            registered = report.result("registered")
            found[name] = recovered_drift(raw, np.asarray(registered.data))
            print(f"{name}: a {output_node(registered)['op']} over T, {registered.axis_labels} "
                  f"{tuple(np.shape(registered.data))}")
            for receipt in report.receipts:
                print(f"  wrote {receipt.primary}")

    kinds = ("map", "fold")
    header = "frame   " + "".join(f"{kind + ' (y, x)':>18}" for kind in kinds)
    print(header + ("" if truth is None else f"{'true (y, x)':>18}"))
    for t in range(len(next(iter(found.values())))):
        row = f"{t:5d}   " + "".join(f"{f'{d[t][0]:+.2f}, {d[t][1]:+.2f}':>18}" for d in found.values())
        if truth is not None:
            row += f"{f'{truth[t][0]:+.2f}, {truth[t][1]:+.2f}':>18}"
        print(row)
    if truth is None:
        return 0
    errors = {kind: float(np.abs(d - truth).max()) for kind, d in zip(kinds, found.values())}
    print(f"largest error: map {errors['map']:.2f} px, fold {errors['fold']:.2f} px")
    ok = errors["fold"] <= TOLERANCE
    print("the fold recovered the drift" if ok else "the fold did NOT recover the drift")
    if errors["map"] > TOLERANCE:
        print("the map lost track once the sample no longer looked like frame 0")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
