"""Candidate objects in one frame, and what each looks like.

The proposer is tuned for *recall*: it should find every object the user
might want, junk included. Deciding which of them the user wants is the
learner's job (:mod:`.learner`), so the proposer's sensitivity is the only
threshold a user normally touches.

Three modes:

- ``cells`` (default): smoothed image minus a local background, a threshold
  at ``k`` robust standard deviations of the residual, connected components.
  For nuclei and cell bodies.
- ``spots``: a difference of Gaussians at the object size, then the same
  threshold. For vesicles, beads and puncta.
- ``any``: both, at a fine and a coarse scale, duplicates removed. Finds
  structures of unknown size and shape, so the learner can decide what the
  user means ("structure agnostic").

Every measurement is made on a frame binned so its longest side is at most
``max_side`` pixels (cost), and reported in the full frame's pixels.
Features are *relative* (contrast to the local background, shape, texture),
so a profile learned at one laser power or gain still holds at another and
bleaching does not look like a different object -- provided the camera's
offset (what it reads with no light, ``offset_adu``) is subtracted: an
offset adds to signal and background alike and compresses every ratio.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np
from scipy import ndimage as ndi

MODES = ("cells", "spots", "any")

#: Names of the feature columns, in order (also written into profiles).
FEATURE_NAMES = ("log_area", "contrast", "peak_contrast", "intensity_cv", "extent", "eccentricity",
                 "texture", "edge")

#: Sensitivity 0..1 maps to a threshold of ``K_AT_ZERO`` .. ``K_AT_ONE``
#: robust standard deviations of the background-subtracted frame.
K_AT_ZERO = 9.0
K_AT_ONE = 3.0


@dataclass(frozen=True)
class ProposerSettings:
    """What the user sets. Sizes are in the full frame's pixels."""
    mode: str = "cells"
    sensitivity: float = 0.5
    object_size_px: float = 20.0      # typical diameter: sets smoothing, DoG scale and background window
    min_area_px: int = 12
    max_area_px: int = 0              # 0: no upper limit
    max_side: int = 512               # frames are binned so their longest side is at most this
    offset_adu: float = 0.0           # what the camera reads with no light; subtracted first

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f"Auto ROI mode {self.mode!r} is not one of {', '.join(MODES)}")
        if not 0.0 <= float(self.sensitivity) <= 1.0:
            raise ValueError(f"sensitivity must be between 0 and 1, not {self.sensitivity}")
        if float(self.object_size_px) <= 0:
            raise ValueError(f"object size must be positive, not {self.object_size_px}")
        if int(self.max_side) < 32:
            raise ValueError(f"max_side must be at least 32 pixels, not {self.max_side}")

    @property
    def threshold_k(self) -> float:
        return K_AT_ZERO + (K_AT_ONE - K_AT_ZERO) * float(self.sensitivity)

    def to_dict(self) -> dict:
        return {"mode": self.mode, "sensitivity": float(self.sensitivity),
                "object_size_px": float(self.object_size_px), "min_area_px": int(self.min_area_px),
                "max_area_px": int(self.max_area_px), "max_side": int(self.max_side),
                "offset_adu": float(self.offset_adu)}

    @classmethod
    def from_dict(cls, data: dict | None) -> "ProposerSettings":
        data = dict(data or {})
        known = {k: data[k] for k in ("mode", "sensitivity", "object_size_px", "min_area_px", "max_area_px",
                                      "max_side", "offset_adu") if k in data}
        return cls(**known)


@dataclass
class Candidate:
    """One proposed object. ``box`` is (row0, col0, row1, col1) as pixel
    edges of the full frame; ``mask`` is the object's pixels inside the box
    of the *binned* frame, with ``bin`` the binning factor."""
    box: tuple
    centroid: tuple
    area_px: float
    features: np.ndarray
    mask: np.ndarray = field(repr=False)
    mask_origin: tuple = (0, 0)     # (row, col) of mask[0, 0] in the binned frame
    bin: int = 1
    scale: str = "fine"

    def full_mask(self, shape) -> np.ndarray:
        """The object's pixels as a boolean image of the full frame's ``shape``."""
        out = np.zeros(tuple(shape), dtype=bool)
        f = int(self.bin)
        r0, c0 = self.mask_origin
        big = np.repeat(np.repeat(self.mask, f, axis=0), f, axis=1)
        R0, C0 = r0 * f, c0 * f
        R1, C1 = min(R0 + big.shape[0], out.shape[0]), min(C0 + big.shape[1], out.shape[1])
        if R1 > R0 and C1 > C0:
            out[R0:R1, C0:C1] = big[: R1 - R0, : C1 - C0]
        return out


def bin_factor(shape, max_side: int) -> int:
    return max(1, int(math.ceil(max(int(s) for s in shape) / float(max_side))))


def bin_frame(frame: np.ndarray, factor: int) -> np.ndarray:
    """Block mean (the frame trimmed to a multiple of ``factor``), float32."""
    image = np.asarray(frame, dtype=np.float32)
    if image.ndim != 2:
        raise ValueError(f"Auto ROI needs a 2D frame, not shape {image.shape}")
    if factor == 1:
        return image
    rows, cols = (image.shape[0] // factor) * factor, (image.shape[1] // factor) * factor
    image = image[:rows, :cols]
    return image.reshape(rows // factor, factor, cols // factor, factor).mean(axis=(1, 3))


def local_background(image: np.ndarray, object_size: float) -> np.ndarray:
    """The background under the objects: a smooth lower envelope (minimum
    then mean filter over about 2.5 object diameters, on a lightly smoothed
    4x subsampled copy), lifted by the median of what lies above it -- most
    pixels are background, and the minimum of noisy pixels sits below the
    true level."""
    step = 4 if min(image.shape) >= 64 else 1
    small = ndi.gaussian_filter(image, 1.0)[::step, ::step]
    window = max(3, int(round(2.5 * object_size / step)) | 1)
    env = ndi.uniform_filter(ndi.minimum_filter(small, window), window)
    if step == 1:
        return _lifted(image, env)
    full = ndi.zoom(env, step, order=1)
    out = np.empty_like(image)
    rows, cols = min(full.shape[0], image.shape[0]), min(full.shape[1], image.shape[1])
    out[:rows, :cols] = full[:rows, :cols]
    if rows < image.shape[0]:
        out[rows:, :cols] = full[rows - 1:rows, :cols]
    if cols < image.shape[1]:
        out[:, cols:] = out[:, cols - 1:cols]
    return _lifted(image, out)


def _lifted(image: np.ndarray, envelope: np.ndarray) -> np.ndarray:
    residual = (image - envelope).ravel()
    if residual.size > 65536:
        residual = residual[:: residual.size // 65536]
    return envelope + float(np.median(residual))


def robust_sigma(values: np.ndarray) -> float:
    flat = np.asarray(values, dtype=np.float32).ravel()
    if flat.size > 65536:
        flat = flat[:: flat.size // 65536]
    med = float(np.median(flat))
    return max(1.4826 * float(np.median(np.abs(flat - med))), 1e-6)


def _components(mask: np.ndarray, image: np.ndarray, background: np.ndarray, settings: ProposerSettings,
                factor: int, scale: str) -> list[Candidate]:
    labels, n = ndi.label(mask)
    if n == 0:
        return []
    min_area = max(1.0, settings.min_area_px / float(factor * factor))
    max_area = settings.max_area_px / float(factor * factor) if settings.max_area_px else math.inf
    flat = labels.ravel()
    count = np.bincount(flat, minlength=n + 1)[1:].astype(np.float64)

    def total(weights):
        return np.bincount(flat, weights=weights, minlength=n + 1)[1:]

    rows, cols = np.indices(labels.shape)
    y, x = rows.ravel().astype(np.float64), cols.ravel().astype(np.float64)
    values = image.ravel().astype(np.float64)
    back = np.maximum(background.ravel().astype(np.float64), 1e-6)
    mean_y, mean_x = total(y) / count, total(x) / count
    cyy = total(y * y) / count - mean_y ** 2
    cxx = total(x * x) / count - mean_x ** 2
    cxy = total(x * y) / count - mean_x * mean_y
    trace, det = cyy + cxx, cyy * cxx - cxy ** 2
    root = np.sqrt(np.maximum(trace * trace / 4 - det, 0))
    major = np.maximum(trace / 2 + root, 1e-9)
    minor = np.maximum(trace / 2 - root, 0)
    eccentricity = np.sqrt(np.clip(1 - minor / major, 0, 1))
    mean = total(values) / count
    spread = np.sqrt(np.maximum(total(values * values) / count - mean ** 2, 0))
    back_mean = total(back) / count
    peak = ndi.maximum(image, labels, np.arange(1, n + 1))
    smooth = ndi.gaussian_filter(image, 1.0)
    texture = total(np.abs(ndi.laplace(smooth)).ravel()) / count
    edge = total(ndi.gaussian_gradient_magnitude(image, 1.0).ravel()) / count
    slices = ndi.find_objects(labels)
    scale_mean = np.maximum(np.abs(mean), 1e-6)
    candidates = []
    for i, sl in enumerate(slices):
        if sl is None or not (min_area <= count[i] <= max_area):
            continue
        box_area = (sl[0].stop - sl[0].start) * (sl[1].stop - sl[1].start)
        features = np.array([
            math.log(count[i] * factor * factor),
            mean[i] / back_mean[i],
            peak[i] / back_mean[i],
            spread[i] / scale_mean[i],
            count[i] / box_area,
            eccentricity[i],
            texture[i] / scale_mean[i],
            edge[i] / scale_mean[i],
        ], dtype=np.float64)
        if not np.all(np.isfinite(features)):
            continue
        candidates.append(Candidate(
            box=(float(sl[0].start * factor), float(sl[1].start * factor),
                 float(sl[0].stop * factor), float(sl[1].stop * factor)),
            centroid=((mean_y[i] + 0.5) * factor - 0.5, (mean_x[i] + 0.5) * factor - 0.5),
            area_px=float(count[i] * factor * factor), features=features,
            mask=labels[sl] == (i + 1), mask_origin=(sl[0].start, sl[1].start), bin=factor, scale=scale))
    return candidates


def box_iou(a, b) -> float:
    rows = min(a[2], b[2]) - max(a[0], b[0])
    cols = min(a[3], b[3]) - max(a[1], b[1])
    if rows <= 0 or cols <= 0:
        return 0.0
    inter = rows * cols
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def box_overlap(a, b) -> float:
    """Intersection over the smaller box's area (1: one box inside the other)."""
    rows = min(a[2], b[2]) - max(a[0], b[0])
    cols = min(a[3], b[3]) - max(a[1], b[1])
    if rows <= 0 or cols <= 0:
        return 0.0
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return rows * cols / smaller if smaller > 0 else 0.0


def _threshold_candidates(image, background, settings, factor, sigma, scale):
    residual = ndi.gaussian_filter(image, sigma) - background
    mask = residual > settings.threshold_k * robust_sigma(residual)
    return _components(mask, image, background, settings, factor, scale)


def _spot_candidates(image, background, settings, factor, size):
    s = max(0.7, size / (2.0 * math.sqrt(2.0)))
    dog = ndi.gaussian_filter(image, s) - ndi.gaussian_filter(image, 1.6 * s)
    mask = dog > settings.threshold_k * robust_sigma(dog)
    return _components(mask, image, background, settings, factor, "spot")


def propose(frame: np.ndarray, settings: ProposerSettings | None = None) -> list[Candidate]:
    """Candidate objects in ``frame`` (2D, any numeric type)."""
    settings = settings or ProposerSettings()
    factor = bin_factor(np.shape(frame), settings.max_side)
    image = bin_frame(frame, factor)
    if settings.offset_adu:
        image = image - np.float32(settings.offset_adu)
    size = float(settings.object_size_px) / factor
    background = local_background(image, max(size, 3.0))
    if settings.mode == "cells":
        return _threshold_candidates(image, background, settings, factor, max(1.0, size / 8.0), "fine")
    if settings.mode == "spots":
        return _spot_candidates(image, background, settings, factor, size)
    # Fine and coarse thresholds see the same objects at two scales: keep the
    # coarse one where they overlap (the fine scale splits textured objects).
    kept: list[Candidate] = []
    for candidate in (_threshold_candidates(image, background, settings, factor, max(1.5, size / 4.0), "coarse")
                      + _threshold_candidates(image, background, settings, factor, 1.0, "fine")):
        if all(box_overlap(candidate.box, other.box) < 0.7 for other in kept):
            kept.append(candidate)
    # Spots are a different structure and may sit inside a larger object:
    # only a spot that *is* an object already kept is dropped.
    for candidate in _spot_candidates(image, background, settings, factor, max(2.0, size / 3.0)):
        if all(box_iou(candidate.box, other.box) < 0.6 for other in kept):
            kept.append(candidate)
    return kept


def with_mode(settings: ProposerSettings, mode: str) -> ProposerSettings:
    return replace(settings, mode=mode)
