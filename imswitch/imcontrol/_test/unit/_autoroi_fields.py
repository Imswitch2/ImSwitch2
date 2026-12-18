"""Synthetic fields for the Auto ROI tests: the scene of the simulation
behind the design (``docs/auto-roi.rst``), smaller so a test stays fast.

Each field holds interphase nuclei, mitotic nuclei (smaller, brighter,
granular), debris (tiny, bright), out-of-focus cells (wide, dim, blurred)
and clumps of touching nuclei, on an uneven background with Poisson noise.
:func:`truth_of` names the generating object of each proposal.
"""

from __future__ import annotations

import numpy as np
from scipy import ndimage as ndi

KINDS = ("interphase", "mitotic", "debris", "out_of_focus", "clump")


def field(rng: np.random.Generator, size: int = 256, scale: float = 1.0, blur: float = 0.0,
          counts: dict | None = None):
    """(image, ids, kinds): ``ids`` the generating object per pixel (0 none),
    ``kinds[id]`` its kind."""
    counts = counts or {"interphase": int(rng.integers(5, 8)), "mitotic": int(rng.integers(1, 3)),
                        "debris": int(rng.integers(1, 4)), "out_of_focus": int(rng.integers(0, 2)),
                        "clump": int(rng.integers(0, 2))}
    img = np.zeros((size, size), np.float32)
    oof = np.zeros((size, size), np.float32)
    ids = np.zeros((size, size), np.int32)
    kinds = [None]
    yy, xx = np.mgrid[0:size, 0:size]

    def ellipse(cy, cx, a, b, th):
        R = int(max(a, b)) + 3
        y0, y1, x0, x1 = max(cy - R, 0), min(cy + R, size), max(cx - R, 0), min(cx + R, size)
        Y, X = yy[y0:y1, x0:x1] - cy, xx[y0:y1, x0:x1] - cx
        u = (X * np.cos(th) + Y * np.sin(th)) / a
        v = (-X * np.sin(th) + Y * np.cos(th)) / b
        return (slice(y0, y1), slice(x0, x1)), u * u + v * v

    for kind, n in counts.items():
        for _ in range(n):
            cy, cx = (int(v) for v in rng.integers(18, size - 18, 2))
            oid = len(kinds)
            kinds.append(kind)
            if kind == "interphase":
                a = rng.uniform(9, 14)
                sl, r2 = ellipse(cy, cx, a, a * rng.uniform(0.65, 0.95), rng.uniform(0, np.pi))
                m = r2 < 1
                tex = 1 + 0.15 * rng.standard_normal(m.shape)
                img[sl] += np.where(m, rng.uniform(120, 220) * (1 - 0.35 * r2) * tex, 0)
                ids[sl][m] = oid
            elif kind == "mitotic":
                a = rng.uniform(6, 8.5)
                sl, r2 = ellipse(cy, cx, a, a * rng.uniform(0.85, 1.0), rng.uniform(0, np.pi))
                m = r2 < 1
                tex = np.clip(1 + 0.55 * rng.standard_normal(m.shape), 0.2, None)
                img[sl] += np.where(m, rng.uniform(260, 420) * tex, 0)
                ids[sl][m] = oid
            elif kind == "debris":
                a = rng.uniform(2, 4.5)
                sl, r2 = ellipse(cy, cx, a, a * rng.uniform(0.6, 1.0), rng.uniform(0, np.pi))
                m = r2 < 1
                img[sl] += np.where(m, rng.uniform(200, 500), 0)
                ids[sl][m] = oid
            elif kind == "out_of_focus":
                a = rng.uniform(10, 15)
                sl, r2 = ellipse(cy, cx, a, a * rng.uniform(0.7, 0.95), rng.uniform(0, np.pi))
                oof[sl] += np.where(r2 < 1, rng.uniform(70, 120), 0)
                ids[sl][(r2 < 1.6) & (ids[sl] == 0)] = oid
            else:  # clump: 2-3 touching nuclei, one region
                th0 = rng.uniform(0, np.pi)
                for j in range(int(rng.integers(2, 4))):
                    a = rng.uniform(9, 13)
                    sl, r2 = ellipse(int(cy + 15 * j * np.sin(th0)), int(cx + 15 * j * np.cos(th0)), a, a * 0.85,
                                     rng.uniform(0, np.pi))
                    m = r2 < 1
                    img[sl] += np.where(m, rng.uniform(120, 220) * (1 - 0.35 * r2), 0)
                    ids[sl][m] = oid
    img = ndi.gaussian_filter(img, 1.0 + blur) + ndi.gaussian_filter(oof, 5.0)
    background = 40.0 + 8.0 * ndi.gaussian_filter(rng.standard_normal((size, size)), size / 8) * (size / 8)
    img = scale * img + background
    return rng.poisson(np.clip(img, 0, None)).astype(np.float32), ids, kinds


def truth_of(candidates, ids: np.ndarray, kinds: list) -> list[str]:
    """The kind of the object each candidate overlaps most ("noise": none)."""
    out = []
    for c in candidates:
        mask = c.full_mask(ids.shape)
        hit = ids[mask & (ids > 0)]
        if hit.size == 0:
            out.append("noise")
            continue
        values, counts = np.unique(hit, return_counts=True)
        out.append(kinds[int(values[np.argmax(counts)])])
    return out
