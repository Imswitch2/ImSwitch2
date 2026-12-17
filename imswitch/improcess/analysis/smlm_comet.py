"""Qt-free pieces of the COMET drift correction: input, memory, progress, drift.

What the ``smlm-drift-comet`` and ``smlm-drift-apply`` processors delegate
to. Nothing here imports Qt, and ``comet`` / ``comet_fiducials`` (the optional
``comet-smlm`` package) are imported only inside the functions that call them.

* **Input** -- :func:`prepare_input` validates what COMET is handed,
  :func:`subsample` keeps a reproducible random share of it,
  :func:`exclusion_mask` takes fiducial discs out of it and
  :func:`group_means` replaces blinking repeats by one mean each. All of them
  shape the *estimate*; the drift is applied to every localization afterwards
  (:func:`correct_localizations`).
* **Drift as an object** -- :class:`DriftModel`: the window drifts (knots), an
  anchor, an interpolation and the frame range they are good for. It evaluates
  at any frame, and reads and writes two file formats: napari-storm's drift
  HDF5 (``napari_storm_drift_schema`` 2, the same datasets and attributes, so
  a drift saved in one program loads in the other) and Picasso's drift text
  file (one row per frame, x and y in camera pixels).
* **Memory** -- :func:`estimate_memory` and :class:`MemoryEstimate`: the
  additional bytes a run needs against the machine's physical memory, with
  the rule *fits* (run) / *possible* (ask first) / neither (refuse unless
  told otherwise).
* **Progress** -- :func:`run_schedule` and :class:`RunProgress`: COMET's
  progress reports turned into a fraction, a sentence and an ETA.
* **Fiducials** -- :func:`detect_fiducials` through ``comet_fiducials``.

Provenance
----------
Written after napari-storm 3.3.0 (https://github.com/napari-storm/napari-storm,
BSD-3-Clause, Copyright (c) 2022 Mark Bates and Lenny Reinkensmeier; licence
text in ``licenses/napari-storm-BSD-3.txt``): ``postprocessing/drift.py``
(:class:`DriftModel` and its HDF5 layout), ``postprocessing/comet_runner.py``
(:func:`prepare_input`, :func:`subsample`), ``postprocessing/pair_budget.py``
(:class:`MemoryEstimate`, the byte count of :func:`estimate_memory`),
``postprocessing/fiducials.py`` (:func:`detect_fiducials`,
:func:`exclusion_mask`) and ``PostProcessing.py`` (:func:`run_schedule`,
:class:`RunProgress`). ImSwitch2 does not import napari-storm for any of it.
The Picasso drift text format follows ``picasso.io.save_drift`` /
``load_drift`` (Jungmann Lab, MIT; ``licenses/picasso-MIT.txt``).
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

#: Value of the ``napari_storm_drift_schema`` attribute this module writes.
DRIFT_SCHEMA = 2

#: Suffixes of the two drift file formats, by format name.
DRIFT_FILE_SUFFIXES: dict[str, tuple[str, ...]] = {
    "hdf5": (".h5", ".hdf5"),
    "picasso": (".txt",),
}

_AXES = ("x", "y", "z")


# --- input ---------------------------------------------------------------------


def prepare_input(coords, frames) -> np.ndarray:
    """``(N, 4)`` float64 ``[x_nm, y_nm, z_nm, frame]`` for COMET, validated.

    COMET indexes its per-frame drift by the frame column, so frames must be
    finite non-negative whole numbers, and at least two distinct ones are
    needed for there to be a drift at all.
    """
    coords = np.asarray(coords, dtype=np.float64)
    frames = np.asarray(frames, dtype=np.float64)
    if frames.ndim != 1 or coords.shape != (len(frames), 3):
        raise ValueError("COMET input needs coordinates shaped (N, 3) and N frames")
    if len(frames) == 0:
        raise ValueError("Cannot estimate drift from an empty localization table")
    if not np.isfinite(coords).all() or not np.isfinite(frames).all():
        raise ValueError("COMET input needs finite coordinates and frames")
    if not np.equal(frames, np.floor(frames)).all() or frames.min() < 0:
        raise ValueError("COMET requires non-negative whole acquisition frames")
    if np.ptp(frames) == 0:
        raise ValueError("At least two distinct acquisition frames are required")
    return np.column_stack((coords, frames))


def subsample_rows(n_rows: int, keep_percent: float, seed: int = 0) -> np.ndarray | None:
    """Sorted row indices of a reproducible random ``keep_percent``, or ``None`` for all.

    The same ``n_rows``, ``keep_percent`` and ``seed`` always give the same
    rows. The pairs COMET searches fall with the square of the share kept.
    """
    keep_percent = float(keep_percent)
    if not 1 <= keep_percent <= 100:
        raise ValueError("Keep between 1 and 100 % of the localizations")
    if keep_percent >= 100 or n_rows <= 2:
        return None
    n_keep = max(2, int(round(n_rows * keep_percent / 100)))
    if n_keep >= n_rows:
        return None
    return np.sort(np.random.default_rng(int(seed)).choice(n_rows, n_keep, replace=False))


def subsample(data: np.ndarray, keep_percent: float, seed: int = 0) -> np.ndarray:
    """A reproducible random ``keep_percent`` of the rows, in their original order."""
    rows = subsample_rows(len(data), keep_percent, seed)
    return data if rows is None else data[rows]


def normalize_discs(discs) -> tuple[tuple[float, float, float], ...]:
    """``[[x_nm, y_nm, radius_nm], ...]`` as a tuple of float triples, validated."""
    if discs is None:
        return ()
    out = []
    for disc in discs:
        values = tuple(float(v) for v in disc)
        if len(values) != 3 or not np.isfinite(values).all() or values[2] < 0:
            raise ValueError(
                "An excluded disc is [x_nm, y_nm, radius_nm] with a non-negative radius, "
                f"got {list(disc)!r}"
            )
        out.append(values)
    return tuple(out)


def exclusion_mask(xy_nm, discs) -> np.ndarray:
    """True for every row inside one of ``discs`` (``[x_nm, y_nm, radius_nm]``).

    Lateral only: a disc spans the whole z range, as a bead does.
    """
    xy = np.asarray(xy_nm, dtype=np.float64)[:, :2]
    mask = np.zeros(len(xy), dtype=bool)
    for x, y, radius in normalize_discs(discs):
        mask |= (xy[:, 0] - x) ** 2 + (xy[:, 1] - y) ** 2 <= radius**2
    return mask


def group_means(locs, *, radius_nm: float, max_dark_frames: int = 0):
    """``(coords (M, 3), frames (M,))``: one mean position per linked emitter.

    The linking is ImProcess's own (:func:`~imswitch.improcess.analysis.smlm_tables.link_localizations`,
    what *SMLM group/link* runs): photon-weighted mean position, at the
    group's first frame. An emitter seen in ten consecutive frames then
    counts once instead of ten times, which is what makes the pair count
    of a dense, slowly blinking sample manageable.
    """
    from imswitch.improcess.analysis.smlm_tables import link_localizations

    merged = link_localizations(
        locs, radius_nm=float(radius_nm), max_dark_frames=int(max_dark_frames)
    )
    coords = np.column_stack([merged.x_nm, merged.y_nm, merged.z_nm]).astype(np.float64)
    return coords, np.asarray(merged.frame, dtype=np.float64)


# --- fiducials -----------------------------------------------------------------


@dataclass(frozen=True)
class FiducialCandidate:
    """One bead COMET's fiducial finder proposes.

    ``status`` is ``accepted`` (high confidence) or ``needs_review``; the
    radius is the cloud's 99th-percentile radius with the local background
    subtracted, which is the disc to exclude.
    """

    x_nm: float
    y_nm: float
    radius_nm: float
    n_locs: int
    status: str = "accepted"

    @property
    def disc(self) -> list[float]:
        """``[x_nm, y_nm, radius_nm]``, as the ``exclude_discs_nm`` parameter takes it."""
        return [float(self.x_nm), float(self.y_nm), float(self.radius_nm)]

    def describe(self) -> str:
        text = (
            f"({self.x_nm:,.0f}, {self.y_nm:,.0f}) nm · r {self.radius_nm:.0f} nm · "
            f"{self.n_locs:,} locs"
        )
        return text if self.status == "accepted" else f"{text} · review"


def detect_fiducials(coords, frames, max_drift_nm: float, progress=None) -> list[FiducialCandidate]:
    """Fiducial candidates in raw nanometres, accepted ones first.

    ``comet_fiducials.find_fiducials`` over a field of view guessed from the
    data (``field_bounds_from_data``): one drift-scale 2D histogram, so two
    beads closer together than ``max_drift_nm`` are reported as one.
    """
    from comet_fiducials import field_bounds_from_data, find_fiducials

    if progress:
        progress("detecting fiducials", {})
    data = np.column_stack(
        (np.asarray(coords, dtype=np.float64), np.asarray(frames, dtype=np.float64))
    )
    data = data[np.isfinite(data).all(axis=1)]
    if len(data) == 0:
        raise ValueError("Cannot look for fiducials in an empty localization table")
    bounds = field_bounds_from_data(data, float(max_drift_nm))
    _centers, report = find_fiducials(data, float(max_drift_nm), bounds)
    candidates = []
    for status in ("accepted", "needs_review"):
        for entry in report.get(status, ()):
            x, y = (float(v) for v in entry["center_nm"])
            candidates.append(
                FiducialCandidate(
                    x, y, max(float(entry["radius_p99_nm"]), 1.0), int(entry["n_locs"]), status
                )
            )
    return candidates


# --- drift as an object --------------------------------------------------------


@dataclass(frozen=True)
class DriftModel:
    """A drift: displacements at knots, interpolated and clamped to a frame range.

    ``evaluate(frames)`` is the drift (nm, x y z) at those frames, to be
    *subtracted* from the positions. Between the frame range's ends and the
    end knots the spline is used, as COMET does; outside the range the drift
    is held at the nearer end. ``anchor_nm`` is subtracted from every value:
    it fixes the arbitrary translation of a drift. ImSwitch2's COMET runs
    keep COMET's own reference (anchor zero); a napari-storm drift is
    anchored at the acquisition start, and a file without an anchor is read
    that way, as napari-storm reads it.

    ``clock`` is ``frame`` for camera data. napari-storm also writes ``trace``
    drifts (MINFLUX, with ``rank_times``); they are read and written so a
    file survives the round trip, and refused where a frame is needed.
    """

    knots: np.ndarray
    displacements_nm: np.ndarray
    clock: str = "frame"
    rank_times: np.ndarray | None = None
    provenance: dict = field(default_factory=dict)
    anchor_nm: np.ndarray | None = None
    interpolation: str = "cubic"
    frame_range: tuple | None = None

    def __post_init__(self):
        from scipy.interpolate import CubicSpline

        knots = np.array(self.knots, dtype=np.float64, copy=True)
        values = np.array(self.displacements_nm, dtype=np.float64, copy=True)
        if knots.ndim != 1 or len(knots) < 2 or values.shape != (len(knots), 3):
            raise ValueError("Drift needs at least two knots and three coordinates per knot")
        if (
            not np.isfinite(knots).all()
            or not np.isfinite(values).all()
            or np.any(np.diff(knots) <= 0)
        ):
            raise ValueError("Drift knots must be finite and strictly increasing")
        if self.clock not in ("frame", "trace") or self.interpolation not in ("cubic", "linear"):
            raise ValueError("Unsupported drift clock or interpolation")
        span = (
            (float(knots[0]), float(knots[-1]))
            if self.frame_range is None
            else tuple(float(v) for v in self.frame_range)
        )
        if (
            len(span) != 2
            or not np.isfinite(span).all()
            or span[0] > min(span[1], knots[0])
            or span[1] < knots[-1]
        ):
            raise ValueError("The drift's frame range must enclose its knots")
        if self.anchor_nm is None:
            # Only the arbitrary translation: zero drift at the acquisition start.
            anchor = (
                np.asarray(CubicSpline(knots, values, axis=0)(span[0]))
                if self.interpolation == "cubic"
                else values[0].copy()
            )
        else:
            anchor = np.array(self.anchor_nm, dtype=np.float64, copy=True)
        if anchor.shape != (3,) or not np.isfinite(anchor).all():
            raise ValueError("Invalid drift anchor")
        object.__setattr__(self, "frame_range", span)
        object.__setattr__(self, "provenance", dict(self.provenance or {}))
        for name, array in (("knots", knots), ("displacements_nm", values), ("anchor_nm", anchor)):
            array.flags.writeable = False
            object.__setattr__(self, name, array)
        if self.rank_times is not None:
            times = np.array(self.rank_times, dtype=np.float64, copy=True)
            if times.ndim != 1 or not np.isfinite(times).all() or np.any(np.diff(times) <= 0):
                raise ValueError("Trace times must be finite and strictly increasing")
            times.flags.writeable = False
            object.__setattr__(self, "rank_times", times)

    # -- making one -----------------------------------------------------------

    @classmethod
    def from_trace(cls, frames, drift_x_nm, drift_y_nm, drift_z_nm=None, *, provenance=None):
        """A model that reproduces a per-frame trace (linear between its rows).

        For a drift that exists only as a curve: the built-in
        cross-correlation correction's, or a Picasso drift file's. The
        anchor is zero, so ``evaluate`` returns the trace itself.
        """
        frames = np.asarray(frames, dtype=np.float64)
        columns = [np.asarray(drift_x_nm, dtype=np.float64), np.asarray(drift_y_nm, dtype=np.float64)]
        columns.append(
            np.zeros(len(frames)) if drift_z_nm is None else np.asarray(drift_z_nm, dtype=np.float64)
        )
        if any(column.shape != frames.shape for column in columns):
            raise ValueError("A drift trace needs one value per frame on every axis")
        if len(frames) == 1:
            # One frame is a constant drift; two knots make it a model.
            frames = np.array([frames[0], frames[0] + 1.0])
            columns = [np.repeat(column, 2) for column in columns]
        return cls(
            frames,
            np.column_stack(columns),
            interpolation="linear",
            anchor_nm=np.zeros(3),
            provenance=dict(provenance or {}),
        )

    # -- using it -------------------------------------------------------------

    def evaluate(self, frames) -> np.ndarray:
        """Drift in nm, shaped ``(len(frames), 3)``, at ``frames`` (clamped to the range)."""
        from scipy.interpolate import CubicSpline

        t = np.asarray(frames, dtype=np.float64)
        if not np.isfinite(t).all():
            raise ValueError("Cannot evaluate drift at non-finite frames")
        t = np.clip(t, self.frame_range[0], self.frame_range[1])
        if self.interpolation == "cubic":
            result = CubicSpline(self.knots, self.displacements_nm, axis=0)(t)
        else:
            result = np.stack(
                [np.interp(t, self.knots, self.displacements_nm[:, i]) for i in range(3)],
                axis=-1,
            )
        return result - self.anchor_nm

    def per_frame(self, first=None, last=None) -> tuple[np.ndarray, np.ndarray]:
        """``(frames, drift (F, 3))`` for every whole frame from ``first`` to ``last``.

        The model's own frame range by default.
        """
        first = math.ceil(self.frame_range[0]) if first is None else int(first)
        last = math.floor(self.frame_range[1]) if last is None else int(last)
        frames = np.arange(first, max(first, last) + 1, dtype=np.int64)
        return frames, self.evaluate(frames)

    def clamped_rows(self, frames) -> int:
        """How many of ``frames`` lie outside the range the drift was estimated over."""
        frames = np.asarray(frames, dtype=np.float64)
        return int(np.count_nonzero((frames < self.frame_range[0]) | (frames > self.frame_range[1])))

    @property
    def has_z(self) -> bool:
        """Whether the drift moves z at all (a lateral-only drift is exactly zero there)."""
        return bool(np.any(np.abs(self.displacements_nm[:, 2] - self.anchor_nm[2]) > 1e-9))

    # -- napari-storm drift HDF5 ---------------------------------------------

    def save(self, path) -> Path:
        """Write napari-storm's drift HDF5 (schema 2). Same datasets, same attributes."""
        import h5py

        path = Path(path)
        with h5py.File(str(path), "w") as f:
            g = f.create_group("drift")
            g["center_frames"] = self.knots
            g["drift_per_segment_nm"] = self.displacements_nm
            g["anchor_nm"] = self.anchor_nm
            if self.rank_times is not None:
                g["rank_times_s"] = self.rank_times
            g["frame_range"] = np.asarray(self.frame_range, dtype=float)
            f.attrs["napari_storm_drift_schema"] = DRIFT_SCHEMA
            f.attrs["clock"] = self.clock
            f.attrs["interpolation"] = self.interpolation
            f.attrs["provenance"] = json.dumps(_jsonable(self.provenance))
        return path

    @classmethod
    def load(cls, path, *, legacy_clock: str | None = "frame") -> "DriftModel":
        """Read a napari-storm drift HDF5, or a correction-details file COMET wrote.

        COMET's own file has no clock attribute; ``legacy_clock`` says what it
        is then (frames, for everything ImSwitch2 handles). Windows a
        quality-control backend flagged (NaN) are dropped, as COMET itself
        interpolates over the others.
        """
        import h5py

        with h5py.File(str(path), "r") as f:
            if "drift" not in f:
                raise ValueError(f"{Path(path).name} is not a drift file: it has no 'drift' group")
            clock = f.attrs.get("clock", legacy_clock)
            if clock is None:
                raise ValueError(
                    "This drift file has no clock metadata; say whether it is frame or trace"
                )
            g = f["drift"]
            knots = g["center_frames"][:]
            values = g["drift_per_segment_nm"][:]
            valid = np.isfinite(knots) & np.isfinite(values).all(axis=1)
            return cls(
                knots[valid],
                values[valid],
                frame_range=tuple(g["frame_range"][:]) if "frame_range" in g else None,
                clock=_text(clock),
                rank_times=g["rank_times_s"][:] if "rank_times_s" in g else None,
                anchor_nm=g["anchor_nm"][:] if "anchor_nm" in g else None,
                interpolation=_text(f.attrs.get("interpolation", "cubic")),
                provenance=json.loads(_text(f.attrs.get("provenance", "{}"))),
            )

    # -- Picasso drift text ---------------------------------------------------

    def save_picasso(self, path, *, pixel_size_nm: float, n_frames: int | None = None,
                     with_z: bool | None = None) -> Path:
        """Write Picasso's drift ``.txt``: one row per frame from 0, x and y in pixels.

        As ``picasso.io.save_drift``: space-separated, ``\\r\\n`` line ends,
        columns x y (and z, in nm, for a 3D drift), the values Picasso
        subtracts from the positions. Picasso wants exactly as many rows as
        the movie has frames (``n_frames``; the end of the model's frame
        range by default). Frames before the first one the drift covers
        take the drift at that first frame.
        """
        if pixel_size_nm is None or not float(pixel_size_nm) > 0:
            raise ValueError("A Picasso drift file is in camera pixels: the pixel size is needed")
        if self.clock != "frame":
            raise ValueError("Only a drift on the frame clock can be written as a Picasso drift file")
        if n_frames is None:
            n_frames = int(math.floor(self.frame_range[1])) + 1
        if n_frames < 1:
            raise ValueError("A Picasso drift file needs at least one frame")
        drift = self.evaluate(np.arange(int(n_frames)))
        columns = [drift[:, 0] / float(pixel_size_nm), drift[:, 1] / float(pixel_size_nm)]
        if self.has_z if with_z is None else with_z:
            columns.append(drift[:, 2])
        path = Path(path)
        # A binary handle, so the explicit "\r\n" is not newline-translated again.
        with open(path, "wb") as handle:
            np.savetxt(handle, np.column_stack(columns), newline="\r\n")
        return path

    @classmethod
    def load_picasso(cls, path, *, pixel_size_nm: float) -> "DriftModel":
        """Read a Picasso drift ``.txt`` (row i is frame i; x, y in pixels, z in nm)."""
        if pixel_size_nm is None or not float(pixel_size_nm) > 0:
            raise ValueError("A Picasso drift file is in camera pixels: the pixel size is needed")
        rows = np.loadtxt(str(path), ndmin=2)
        if rows.ndim != 2 or rows.shape[1] not in (2, 3) or len(rows) == 0:
            raise ValueError(
                f"{Path(path).name} is not a Picasso drift file: expected rows of x y (z), "
                f"got an array shaped {rows.shape}"
            )
        if not np.isfinite(rows).all():
            raise ValueError(f"{Path(path).name} holds non-finite drift values")
        return cls.from_trace(
            np.arange(len(rows)),
            rows[:, 0] * float(pixel_size_nm),
            rows[:, 1] * float(pixel_size_nm),
            rows[:, 2] if rows.shape[1] == 3 else None,
            provenance={"source": "picasso drift file", "file": Path(path).name},
        )


def drift_file_format(path) -> str:
    """``hdf5`` or ``picasso``, by the file's suffix."""
    suffix = Path(path).suffix.lower()
    for name, suffixes in DRIFT_FILE_SUFFIXES.items():
        if suffix in suffixes:
            return name
    raise ValueError(
        f"Unknown drift file type {suffix or Path(path).name!r}: use .h5 / .hdf5 "
        "(napari-storm drift) or .txt (Picasso drift)"
    )


def save_drift(model: DriftModel, path, *, pixel_size_nm: float | None = None,
               n_frames: int | None = None, with_z: bool | None = None) -> Path:
    """Write ``model`` in the format ``path``'s suffix names."""
    if drift_file_format(path) == "hdf5":
        return model.save(path)
    return model.save_picasso(path, pixel_size_nm=pixel_size_nm, n_frames=n_frames, with_z=with_z)


def load_drift(path, *, pixel_size_nm: float | None = None) -> DriftModel:
    """Read a drift file in the format its suffix names.

    ``pixel_size_nm`` is the camera pixel size of the table the drift is for;
    only a Picasso file (pixels) needs it.
    """
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"Drift file not found: {path}")
    if drift_file_format(path) == "hdf5":
        return DriftModel.load(path)
    return DriftModel.load_picasso(path, pixel_size_nm=pixel_size_nm)


def correct_localizations(locs, model: DriftModel, *, with_z: bool = True) -> np.recarray:
    """A copy of ``locs`` with ``model``'s drift subtracted from every row.

    Every row, whatever share of them the drift was estimated from. Rows
    outside the model's frame range take the drift at the nearer end.
    """
    if model.clock != "frame":
        raise ValueError(
            "This drift is on a trace clock (MINFLUX); a localization table needs one on frames"
        )
    table = np.asarray(locs).copy().view(np.recarray)
    drift = model.evaluate(np.asarray(table.frame, dtype=np.float64))
    for index, axis in enumerate(_AXES if with_z else _AXES[:2]):
        column = f"{axis}_nm"
        table[column] = (
            np.asarray(table[column], dtype=np.float64) - drift[:, index]
        ).astype(table[column].dtype)
    return table


def _text(value) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def _jsonable(value):
    """``value`` with numpy scalars and arrays turned into plain JSON types."""
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


# --- memory --------------------------------------------------------------------

#: Bytes COMET's pair search holds per pair at its peak on the CPU: the int64
#: pair array (16 B) and its int32 copy (8 B). The optimisation after it keeps
#: the 8 B and allocates nothing per evaluation.
BYTES_PER_PAIR = 24


@dataclass(frozen=True)
class MemoryEstimate:
    """What a COMET run needs on top of what the process holds now."""

    pairs: int
    additional_bytes: int
    resident_bytes: int
    physical_bytes: int
    reserve_bytes: int

    @property
    def additional_gb(self) -> float:
        return self.additional_bytes / 1e9

    @property
    def fits(self) -> bool:
        """Comfortably within memory: the run goes ahead."""
        return (
            self.resident_bytes + self.additional_bytes + self.reserve_bytes
            < self.physical_bytes
        )

    @property
    def possible(self) -> bool:
        """Not comfortable, but the run alone would fit in physical memory: ask first."""
        return self.additional_bytes < self.physical_bytes

    @property
    def verdict(self) -> str:
        """``fits``, ``possible`` (over the comfortable budget) or ``impossible``."""
        return "fits" if self.fits else ("possible" if self.possible else "impossible")

    def suggested_keep_percent(self, keep_percent: float = 100.0) -> int:
        """A share of the localizations that should fit; pairs fall with its square."""
        room = self.physical_bytes - self.resident_bytes - self.reserve_bytes
        share = math.sqrt(max(room, 0) / max(self.additional_bytes, 1))
        return int(max(1, min(99, math.floor(float(keep_percent) * share))))

    def describe(self) -> str:
        text = f"estimated additional memory {self.additional_gb:.2f} GB"
        if self.fits:
            return f"{text} · within budget"
        if self.possible:
            return f"{text} · over the comfortable memory budget (current use plus reserve)"
        return f"{text} · more than this machine's {self.physical_bytes / 1e9:.1f} GB"


def additional_bytes(pairs: int, n_input: int, *, total_rows: int | None = None,
                     frame_count: int = 0) -> int:
    """Conservative extra bytes of a CPU run: pairs, COMET's copies, ours, the per-frame curve."""
    return int(
        int(pairs) * BYTES_PER_PAIR
        + int(frame_count) * 128  # dense frame interpolation and its temporaries
        + int(n_input) * 192  # COMET's copies of its input
        + int(total_rows or n_input) * 64  # the corrected table
        + 256 * 1024**2
    )


def system_memory() -> tuple[int, int] | None:
    """``(physical bytes, this process's resident bytes)``, or ``None`` without psutil."""
    try:
        import psutil

        return int(psutil.virtual_memory().total), int(psutil.Process().memory_info().rss)
    except Exception:  # noqa: BLE001 - the estimate is a courtesy: no psutil, no verdict
        return None


def estimate_memory(pairs: int, n_input: int, *, total_rows: int | None = None,
                    frame_count: int = 0, memory=None) -> MemoryEstimate | None:
    """The memory a run over ``pairs`` pairs needs, against this machine's.

    ``memory`` is ``(physical, resident)`` bytes; asked of the system when
    not given. ``None`` when the system cannot be asked (no ``psutil``):
    there is then no verdict, and nothing is refused.
    """
    memory = system_memory() if memory is None else memory
    if memory is None:
        return None
    physical, resident = (int(v) for v in memory)
    return MemoryEstimate(
        int(pairs),
        additional_bytes(pairs, n_input, total_rows=total_rows, frame_count=frame_count),
        resident,
        physical,
        max(1024**3, int(0.1 * physical)),
    )


# --- progress ------------------------------------------------------------------


def run_schedule(max_drift_nm: float, target_sigma_nm: float) -> tuple[float, int, int]:
    """``(sigma0, expected steps, most steps)`` of a COMET run.

    COMET starts from a kernel a third of the maximum drift wide, divides it
    by 1.5 per accepted step, keeps refining below the target while its
    updates shrink, and stops at 1 nm at the latest.
    """
    sigma0 = float(max_drift_nm) // 3
    if sigma0 <= 0 or target_sigma_nm <= 0:
        raise ValueError("Max drift must be at least 3 nm for COMET's initial kernel width")
    expected = max(1, math.ceil(math.log(sigma0 / target_sigma_nm) / math.log(1.5)) + 1)
    most = math.ceil(math.log(max(sigma0, 1.0)) / math.log(1.5)) + 1
    return sigma0, expected, max(most, expected)


@dataclass(frozen=True)
class CometProgress:
    """One structured progress report of a COMET run, as the panel shows it.

    ``completed`` of ``total`` is the bar (``total`` 0 means "busy, no
    fraction yet"); ``text`` the line beside it.
    """

    stage: str
    fraction: float
    text: str
    run: int = 0
    expected_runs: int = 0
    most_runs: int = 0
    sigma_nm: float | None = None
    eta_s: float | None = None
    completed: int = 0
    total: int = 1000


class RunProgress:
    """COMET's stages turned into a fraction, a sentence and an ETA.

    A tenth of the bar is the preparation (windows, pair search, kernel
    compilation), 85 % the optimizer steps against the number
    :func:`run_schedule` expects, the rest interpolation and correction. The
    ETA is the mean duration of the steps done so far times the steps
    expected to remain; there is none before the first step ends.
    """

    STAGES = {
        "preparing": "Preparing…",
        "grouping": "Linking group means…",
        "detecting fiducials": "Looking for fiducial beads…",
        "counting pairs": "Counting pairs…",
        "memory estimate": "Checking memory…",
        "loading COMET": "Loading COMET…",
        "segmentation": "Windows…",
        "pairs_start": "Pair search…",
        "pairs_done": "Compiling kernels (first run only)…",
        "interpolation": "Interpolating…",
        "apply": "Correcting all localizations…",
    }

    def __init__(self, max_drift_nm: float, target_sigma_nm: float, clock=time.monotonic):
        self.sigma0, self.expected, self.most = run_schedule(max_drift_nm, target_sigma_nm)
        self._clock = clock
        self.first_run_started = None
        self.run = 0
        self.sigma = self.sigma0
        self.fraction = 0.0
        self.eta_s = None
        self.text = "Starting…"

    def update(self, stage: str, info: dict | None = None) -> CometProgress:
        info = info or {}
        if stage in ("run_start", "evaluation", "run_end"):
            self.run = int(info.get("run", self.run))
            self.sigma = float(info.get("sigma_nm", self.sigma))
            if self.first_run_started is None:
                self.first_run_started = self._clock()
            done = max(0, self.run - 1) + (
                1.0 if stage == "run_end" else 0.5 if stage == "evaluation" else 0.0
            )
            self.fraction = 0.1 + 0.85 * min(1.0, done / self.expected)
            text = (
                f"Step {self.run} of ~{self.expected} (≤ {self.most}) · σ {self.sigma:.1f} nm"
            )
            if self.run > 1:
                per_step = (self._clock() - self.first_run_started) / (self.run - 1)
                self.eta_s = max(0.0, (self.expected - self.run + 1) * per_step)
                text += f" · ETA {self.eta_s:.0f} s"
            self.text = text
        elif stage in self.STAGES:
            self.text = self.STAGES[stage]
            if stage == "pairs_done" and info.get("n_pairs") is not None:
                self.text = f"{int(info['n_pairs']):,} pairs · " + self.text
            self.fraction = {"interpolation": 0.96, "apply": 0.98}.get(
                stage, min(self.fraction, 0.1)
            )
        elif stage == "done":
            self.fraction, self.text, self.eta_s = 1.0, "Done", 0.0
        return CometProgress(
            stage=str(stage),
            fraction=float(self.fraction),
            text=self.text,
            run=self.run,
            expected_runs=self.expected,
            most_runs=self.most,
            sigma_nm=float(self.sigma),
            eta_s=self.eta_s,
            completed=int(round(1000 * self.fraction)),
        )


__all__ = [
    "BYTES_PER_PAIR",
    "DRIFT_FILE_SUFFIXES",
    "DRIFT_SCHEMA",
    "CometProgress",
    "DriftModel",
    "FiducialCandidate",
    "MemoryEstimate",
    "RunProgress",
    "additional_bytes",
    "correct_localizations",
    "detect_fiducials",
    "drift_file_format",
    "estimate_memory",
    "exclusion_mask",
    "group_means",
    "load_drift",
    "normalize_discs",
    "prepare_input",
    "run_schedule",
    "save_drift",
    "subsample",
    "subsample_rows",
    "system_memory",
]
