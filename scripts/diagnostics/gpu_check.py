"""Is the GPU used, and does it pay? No microscope needed.

Run from the repository root, in the ImSwitch2 environment, on the computer
whose GPU you want to check (an NVIDIA PC, or a Mac with Apple silicon):

    python scripts/diagnostics/gpu_check.py [--size 1024] [--planes 8] [--iterations 10]

It prints what ``auto`` chooses and why, the FFT self-check, and for
Richardson-Lucy deconvolution and the FFT panel the time on the CPU and on
the GPU and how far the two results differ. Nothing is written.
"""

from __future__ import annotations

import argparse
import platform
import time

import numpy as np


def _time(fn, repeats=1):
    best = None
    for _ in range(repeats):
        start = time.perf_counter()
        value = fn()
        elapsed = time.perf_counter() - start
        best = elapsed if best is None else min(best, elapsed)
    return value, best


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--size", type=int, default=1024, help="plane size in pixels (square)")
    parser.add_argument("--planes", type=int, default=8)
    parser.add_argument("--iterations", type=int, default=10)
    args = parser.parse_args(argv)

    from imswitch.imcommon.algorithms.spectrum import log_magnitude_cpu, log_magnitude_torch
    from imswitch.imcommon.compute import backend
    from imswitch.improcess.processors.deconvolution.processor import (
        richardson_lucy_2d,
        richardson_lucy_torch,
        theoretical_otf,
    )

    print(f"Python {platform.python_version()} on {platform.platform()}")
    torch = backend.torch_module()
    print(f"PyTorch: {getattr(torch, '__version__', 'not installed')}")
    print(f"GPU PyTorch sees: {backend.gpu_device() or 'none'}")
    target = backend.resolve("auto")
    print(f"auto -> {target.label} ({target.reason})")
    if not target.is_gpu:
        print("No usable GPU: nothing more to compare.")
        return 1
    print("FFT self-check:", backend.self_check("fft")[1])
    print("Richardson-Lucy self-check:", backend.self_check("richardson-lucy")[1])

    rng = np.random.default_rng(0)
    n = int(args.size)
    stack = rng.poisson(100, (int(args.planes), n, n)).astype(np.float32)
    otf = theoretical_otf((2 * n, 2 * n), (65.0, 65.0), model="airy", wavelength_nm=520.0, na=1.4)

    print(f"\nRichardson-Lucy, {args.planes} planes of {n}x{n}, {args.iterations} iterations")
    cpu, cpu_s = _time(lambda: np.stack([richardson_lucy_2d(p, otf, args.iterations) for p in stack]))
    richardson_lucy_torch(stack[:1], otf, 1, target.device)          # warm-up (kernels, caches)
    gpu, gpu_s = _time(lambda: richardson_lucy_torch(stack, otf, args.iterations, target.device))
    error = float(np.max(np.abs(cpu - gpu)) / np.max(np.abs(cpu)))
    print(f"  CPU {cpu_s:.2f} s, {target.label} {gpu_s:.2f} s, x{cpu_s / gpu_s:.1f}; "
          f"largest difference {error:.1e} of the maximum")

    frame = rng.poisson(100, (2048, 2048)).astype(np.uint16)
    print("\nFFT panel, one 2048x2048 frame")
    reference, cpu_s = _time(lambda: log_magnitude_cpu(frame), repeats=3)
    log_magnitude_torch(frame, target.device)                         # warm-up
    spectrum, gpu_s = _time(lambda: log_magnitude_torch(frame, target.device), repeats=5)
    finite = np.isfinite(reference)
    error = float(np.max(np.abs(reference[finite] - spectrum[finite])))
    print(f"  CPU {1e3 * cpu_s:.0f} ms, {target.label} {1e3 * gpu_s:.0f} ms, x{cpu_s / gpu_s:.1f}; "
          f"largest difference {error:.1e} (log10 units)")
    backend.release_memory()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
