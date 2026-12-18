"""Measure what each storage profile costs per frame on this computer.

Writes synthetic Poisson frames with the same keyword arguments the recorder
uses (``storage_profiles.hdf5_dataset_kwargs`` / ``tiff_write_kwargs``), on one
thread like the recorder's writer, into a temporary folder, and prints frames
per second and the compression ratio per profile and format.  No hardware, no
ImSwitch window; real images compress differently from synthetic ones.

Run from the repository root in the ImSwitch2 environment::

    python scripts/diagnostics/benchmark_storage_profiles.py --size 2048 --frames 20 --repeats 3

Profiles whose settings are identical (Default and Compatible (gzip) in HDF5,
Default and Uncompressed in TIFF) differ only by run-to-run noise; the
repeats show how large that is.
"""
import argparse
import os
import statistics
import tempfile
import time

import h5py
import numpy as np

from imswitch.imcontrol.model import storage_profiles as sp


def _frames(size, count, seed=0):
    rng = np.random.default_rng(seed)
    base = rng.uniform(50, 3000, (size, size))
    return [rng.poisson(base).astype(np.uint16) for _ in range(count)]


def _write_hdf5(path, profile, frames):
    shape = frames[0].shape
    kwargs = sp.hdf5_dataset_kwargs(profile, frames[0].dtype, shape)
    with h5py.File(path, 'w') as handle:
        dataset = handle.create_dataset('data', shape=(0, *shape), maxshape=(None, *shape),
                                        dtype=frames[0].dtype, **kwargs)
        for index, frame in enumerate(frames):
            dataset.resize(index + 1, axis=0)
            dataset[index] = frame


def _write_tiff(path, profile, frames):
    import tifffile
    kwargs = sp.tiff_write_kwargs(profile)
    with tifffile.TiffWriter(path) as writer:
        for frame in frames:
            writer.write(frame, contiguous=not kwargs, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--size', type=int, default=2048, help='frame edge in pixels (uint16)')
    parser.add_argument('--frames', type=int, default=20, help='frames written per run')
    parser.add_argument('--repeats', type=int, default=3, help='runs per profile; the median is printed')
    args = parser.parse_args()
    frames = _frames(args.size, args.frames)
    raw = sum(f.nbytes for f in frames)
    print(f'{args.frames} frames of {args.size} x {args.size} uint16, median of {args.repeats} runs')
    print(f'{"profile":20s} {"format":6s} {"frames/s":>9s} {"min-max":>13s} {"ratio":>6s}')
    with tempfile.TemporaryDirectory() as folder:
        for profile in sp.BUILTIN_PROFILES:
            for fmt, write, ext in (('HDF5', _write_hdf5, '.h5'), ('TIFF', _write_tiff, '.tif')):
                ok, why = sp.availability(profile, fmt)
                if not ok:
                    print(f'{profile.name:20s} {fmt:6s} not available: {why}')
                    continue
                rates = []
                path = os.path.join(folder, 'bench' + ext)
                for _ in range(args.repeats):
                    start = time.perf_counter()
                    write(path, profile, frames)
                    rates.append(len(frames) / (time.perf_counter() - start))
                ratio = raw / os.path.getsize(path)
                print(f'{profile.name:20s} {fmt:6s} {statistics.median(rates):9.1f} '
                      f'{min(rates):6.1f}-{max(rates):<6.1f} {ratio:6.2f}')
                os.remove(path)


if __name__ == '__main__':
    main()
