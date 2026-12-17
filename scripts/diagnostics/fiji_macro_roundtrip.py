"""Check the fiji-macro step against YOUR Fiji: manifest, role-model macro, PASS/FAIL.

Starts a headless Fiji host (no window), prints the environment manifest the
step records (ImageJ, Java, the host's pyimagej/scyjava/jpype1/imglyb, update
sites, ij.jar sha256), runs the role-model macro on a synthetic 16-bit image
and compares the output with numpy on every pixel (no tolerance: a 3 x 3
median of integers and an integer threshold have no rounding). Prints PASS or
FAIL and exits 0 or 1.

Usage, from the repository root, in the environment ImSwitch runs in::

    python scripts/diagnostics/fiji_macro_roundtrip.py --fiji /Applications/Fiji
    python scripts/diagnostics/fiji_macro_roundtrip.py --fiji ~/Fiji --python ~/envs/fiji/bin/python

``--python`` is the interpreter that runs the host (the ``fijiPython``
preference); it defaults to this one and must have pyimagej. Nothing is
written outside a temporary folder; Fiji is stopped at the end.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fiji", required=True, help="the Fiji folder (holding jars/, or Fiji.app on macOS)")
    parser.add_argument("--python", default=sys.executable, help="interpreter for the host (needs pyimagej)")
    parser.add_argument("--timeout", type=float, default=600.0, help="bound for the macro, in seconds")
    args = parser.parse_args(argv)

    # Importing imswitch writes the user folder: keep this run out of the real one.
    os.environ["HOME"] = tempfile.mkdtemp(prefix="fiji-macro-check-")
    sys.path.insert(0, str(REPO_ROOT))
    import numpy as np
    from scipy.ndimage import median_filter

    from imswitch.improcess.fiji.preferences import BRIDGE_JARS_DIR, physical_ram_bytes
    from imswitch.improcess.fiji.protocol import resolve_launch_config
    from imswitch.improcess.fiji.session import FijiSession
    from imswitch.improcess.fiji.steps import run_macro_on_result
    from imswitch.improcess.model.array_result import ArrayProcessingResult
    from imswitch.improcess.processors.fiji_macro import ROLE_MODEL_MACRO

    session = None
    try:
        config = resolve_launch_config(args.fiji, ram_bytes=physical_ram_bytes(),
                                       bridge_jars=sorted(BRIDGE_JARS_DIR.glob("*.jar")))
        for note in config.notes:
            print("note:", note)
        started = time.monotonic()
        session = FijiSession(config, python=args.python, headless=True)
        session.start()
        print(f"headless Fiji started in {time.monotonic() - started:.1f} s (log: {session.log_path})")
        print("environment manifest:")
        print(json.dumps(session.environment(), indent=2, sort_keys=True))

        rng = np.random.default_rng(7)
        data = rng.integers(0, 200, (64, 80)).astype(np.uint16)
        source = ArrayProcessingResult("synthetic", data, ["Y", "X"], axis_scales=[0.1, 0.1], scale_unit="um")
        print("macro:\n" + ROLE_MODEL_MACRO)
        t0 = time.monotonic()
        out = run_macro_on_result(session, source, ROLE_MODEL_MACRO, timeout_s=args.timeout)
        print(f"macro ran in {time.monotonic() - t0:.2f} s; output {out.data.dtype}{list(out.data.shape)}, "
              f"axes {out.axis_labels}, scales {out.axis_scales} {out.scale_unit}")
        if out.log.strip():
            print("macro log:\n" + out.log.rstrip())
        for note in out.notes:
            print("note:", note)
        expected = np.where(median_filter(data, size=3, mode="nearest") >= 100, 255, 0).astype(np.uint8)
        problems = []
        if out.data.dtype != expected.dtype or out.data.shape != expected.shape:
            problems.append(f"expected uint8{list(expected.shape)}, got {out.data.dtype}{list(out.data.shape)}")
        else:
            differ = out.data != expected
            interior = int(differ[1:-1, 1:-1].sum())
            border = int(differ.sum()) - interior
            print(f"pixels that differ from numpy: {interior} interior, {border} on the 1-pixel border")
            if interior or border:
                problems.append(f"{interior} interior and {border} border pixels differ")
        if out.axis_scales != [0.1, 0.1] or out.scale_unit != "um":
            problems.append(f"calibration changed: {out.axis_scales} {out.scale_unit}")
        leftover = session.list_images()
        if leftover:
            problems.append(f"{len(leftover)} image(s) left open in the host")
    except Exception as exc:  # noqa: BLE001 - a diagnostic reports, it does not crash
        print(f"FAIL: {type(exc).__name__}: {exc}")
        return 1
    finally:
        if session is not None:
            session.stop()
    if problems:
        print("FAIL: " + "; ".join(problems))
        return 1
    print("PASS: the role-model macro in this Fiji gives numpy's mask on every pixel")
    return 0


if __name__ == "__main__":
    sys.exit(main())
