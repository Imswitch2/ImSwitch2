"""A synthetic recording, so every example here runs without a microscope.

Writes an HDF5 file the way ImControl would (a ``data`` dataset with
``element_size_um``), containing a few blurred blobs on a background.

Without ``axes`` the file names no axes, so ImProcess reads it as
``Frame, Y, X``. A workflow that splits or projects over channels needs them
named: ``axes="CYX"`` records them on the dataset (the ``axes`` attribute).
"""

from pathlib import Path

import h5py
import numpy as np


def write_synthetic_recording(path, *, frames: int = 4, size: int = 96, seed: int = 0, axes: str | None = None) -> Path:
    path = Path(path)
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:size, 0:size]
    stack = np.zeros((frames, size, size), dtype=np.float32)
    for frame in range(frames):
        image = np.full((size, size), 20.0, dtype=np.float32)
        for _ in range(6):
            cy, cx = rng.uniform(10, size - 10, size=2)
            image += 200.0 * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / (2 * 3.0 ** 2))
        stack[frame] = image + rng.normal(0, 3.0, image.shape)
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(str(path), "w") as handle:
        dataset = handle.create_dataset("data", data=stack)
        dataset.attrs["element_size_um"] = [1.0, 0.1, 0.1]
        if axes is not None:
            if len(axes) != stack.ndim:
                raise ValueError(f"axes {axes!r} name {len(axes)} axes; the recording has {stack.ndim}")
            dataset.attrs["axes"] = axes
    return path


def write_side_by_side_snouty(path, *, timepoints: int = 2, planes: int = 8, size: int = 64, seed: int = 0):
    """A SNOUTY time-lapse filed the awkward way: one 3D array, the timepoints'
    skewed stacks placed next to each other along X.

    ``(planes, size, timepoints * size)``; the volumes are returned too, so a
    caller can check that the reshape found them again.
    """
    path = Path(path)
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:size, 0:size]
    volumes = []
    for _ in range(timepoints):
        volume = rng.normal(101.0, 2.0, (planes, size, size)).astype(np.float32)
        for plane in range(planes):
            for _ in range(3):
                cy, cx = rng.uniform(6, size - 6, size=2)
                volume[plane] += 150.0 * np.exp(-((yy - cy) ** 2 + (xx - cx) ** 2) / (2 * 2.0 ** 2))
        volumes.append(volume)
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(str(path), "w") as handle:
        dataset = handle.create_dataset("data", data=np.concatenate(volumes, axis=-1))
        dataset.attrs["axes"] = "ZYX"
    return path, volumes


def write_drifting_stack(path, *, frames: int = 12, size: int = 64, step=(0.7, -0.5), seed: int = 0):
    """A time-lapse that drifts and changes as it goes: ``(T, Y, X)``.

    The sample moves by ``step`` pixels (Y, X) per frame -- a sub-pixel,
    periodic shift, so the drift can be recovered exactly -- and its content
    turns gradually from one texture into another (cells moving, a structure
    bleaching while another appears). Neighbouring frames look alike; the last
    frame shares nothing with the first. Returns the path and the true drift
    of every frame, ``(T, 2)``, relative to the first.
    """
    from scipy import ndimage

    path = Path(path)
    rng = np.random.default_rng(seed)

    def texture():
        noise = rng.normal(size=(size, size))
        smooth = np.real(np.fft.ifft2(ndimage.fourier_gaussian(np.fft.fft2(noise), 2.0)))
        return (smooth - smooth.min()) / np.ptp(smooth)

    first, last = texture(), texture()
    drift = np.array([[frame * step[0], frame * step[1]] for frame in range(frames)], dtype=np.float64)
    stack = np.zeros((frames, size, size), dtype=np.float32)
    for frame in range(frames):
        mix = frame / max(frames - 1, 1)
        content = (1.0 - mix) * first + mix * last
        moved = np.real(np.fft.ifft2(ndimage.fourier_shift(np.fft.fft2(content), drift[frame])))
        stack[frame] = 100.0 + 400.0 * moved
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(str(path), "w") as handle:
        dataset = handle.create_dataset("data", data=stack)
        dataset.attrs["axes"] = "TYX"
    return path, drift
