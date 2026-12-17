"""A tiny ImageJ1 macro interpreter in numpy, for the fake Fiji host.

It knows a whitelist of statements, each modelled on what ImageJ1 does, so
the processor's whole path (send, macro, fetch, provenance) can be tested
without Java. Anything else is refused with ImageJ's own kind of message, as
a macro error, never guessed at:

* ``run("Invert", "stack")`` -- 8-bit only: ``255 - v`` (ImageJ inverts 16-bit
  and float images over ranges this fake does not model, so they are refused);
* ``run("Add...", "value=V stack")`` -- ``v + V``; integer images are rounded
  and clamped to their range, as ImageJ's saturating arithmetic does;
* ``run("Median...", "radius=R stack")`` -- ImageJ's RankFilters median: the
  circular kernel of ``RankFilters.makeLineRadii`` (r^2 = int(R^2) + 1, with
  R in [1.5, 1.75) taken as 1.75 and [2.5, 2.85) as 2.85) and out-of-image
  pixels read as the nearest edge pixel. For R = 1 that is the full 3 x 3
  square, so the result is exact; larger kernels have an odd number of
  pixels too, so the median is exact wherever scipy's and ImageJ's kernels
  agree, which they do by construction here;
* ``setThreshold(L, U);`` then ``run("Convert to Mask", ...)`` -- 8-bit, 255
  where ``L <= v <= U`` and 0 elsewhere. Only the black-background form is
  modelled (options with ``black``, or ``setOption("BlackBackground", true)``);
* ``run("8-bit")`` -- a SIMPLE scaling of the data's own min..max onto 0..255,
  rounded. ImageJ scales by the display range with its own formula, so this
  is an approximation and no test may compare it to real ImageJ numbers;
* ``resetThreshold();``, ``setBatchMode(...)``, ``setOption(...)``,
  ``print("text");`` (to the log), comments and blank lines.

Without ``stack`` a command on a multi-plane image acts on the first plane
only, as ImageJ acts on the current slice.
"""

from __future__ import annotations

import math
import re

import numpy as np

from imswitch.improcess.fiji.protocol import MacroError
from imswitch.improcess.fiji.tracker import parse_run_line

_NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_SET_THRESHOLD = re.compile(rf"^setThreshold\(\s*({_NUMBER})\s*,\s*({_NUMBER})\s*\)$")
_SET_OPTION = re.compile(r'^setOption\(\s*"([^"]+)"\s*,\s*(true|false)\s*\)$')
_PRINT = re.compile(r'^print\(\s*"([^"]*)"\s*\)$')
_IGNORED = re.compile(r"^(resetThreshold\(\s*\)|setBatchMode\(\s*(true|false)\s*\))$")
_INT_RANGE = {np.dtype(np.uint8): (0, 255), np.dtype(np.uint16): (0, 65535)}


def imagej_circular_kernel(radius: float) -> np.ndarray:
    """The footprint ImageJ's RankFilters uses for ``radius`` (``makeLineRadii``)."""
    if 1.5 <= radius < 1.75:
        radius = 1.75
    elif 2.5 <= radius < 2.85:
        radius = 2.85
    r2 = int(radius * radius) + 1
    kernel_radius = int(math.sqrt(r2 + 1e-10))
    size = 2 * kernel_radius + 1
    mask = np.zeros((size, size), bool)
    for dy in range(-kernel_radius, kernel_radius + 1):
        dx = int(math.sqrt(r2 - dy * dy + 1e-10))
        mask[dy + kernel_radius, kernel_radius - dx:kernel_radius + dx + 1] = True
    return mask


def _statements(macro: str) -> list[str]:
    """Statements split at ``;`` and line ends outside string literals; comments dropped."""
    out, current, quote = [], [], None
    text = macro.replace("\r\n", "\n")
    i = 0
    while i < len(text):
        ch = text[i]
        if quote is None and text.startswith("//", i):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        if quote is not None:
            current.append(ch)
            if ch == "\\" and i + 1 < len(text):
                current.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            current.append(ch)
        elif ch in ";\n":
            out.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    out.append("".join(current).strip())
    return [s for s in out if s]


def _option(options: str, key: str):
    match = re.search(rf"(?:^|\s){re.escape(key)}=({_NUMBER})", options)
    return float(match.group(1)) if match else None


def _keyword(options: str, word: str) -> bool:
    return word in options.split()


class FakeMacroRun:
    """One macro run on one (T, Z, C, Y, X) array; ``data`` ends as the image's new pixels."""

    def __init__(self, data: np.ndarray):
        self.data = np.array(data)          # a copy: ImageJ changes the image, the test keeps its input
        self.threshold: tuple[float, float] | None = None
        self.black_background = False
        self.log: list[str] = []

    def run(self, macro: str) -> None:
        for statement in _statements(macro):
            self._statement(statement)

    def _statement(self, statement: str) -> None:
        parsed = parse_run_line(statement)
        if parsed is not None:
            self._command(*parsed)
            return
        match = _SET_THRESHOLD.match(statement)
        if match:
            self.threshold = (float(match.group(1)), float(match.group(2)))
            return
        match = _SET_OPTION.match(statement)
        if match:
            if match.group(1) == "BlackBackground":
                self.black_background = match.group(2) == "true"
            return
        match = _PRINT.match(statement)
        if match:
            self.log.append(match.group(1))
            return
        if _IGNORED.match(statement):
            if statement.startswith("resetThreshold"):
                self.threshold = None
            return
        raise MacroError(f"fake host: statement not modelled: {statement!r}")

    def _planes(self, options: str):
        """Indices (t, z, c) the command acts on: all with ``stack``, else the first plane."""
        n_t, n_z, n_c = self.data.shape[:3]
        if _keyword(options, "stack"):
            return [(t, z, c) for t in range(n_t) for z in range(n_z) for c in range(n_c)]
        return [(0, 0, 0)]

    def _command(self, command: str, options: str) -> None:
        handler = {
            "Invert": self._invert, "Add...": self._add, "Median...": self._median,
            "Convert to Mask": self._mask, "8-bit": self._to_8bit,
        }.get(command)
        if handler is None:
            raise MacroError(f'Unrecognized command: "{command}"')
        handler(options)

    def _invert(self, options: str) -> None:
        if self.data.dtype != np.uint8:
            raise MacroError(f"fake host: Invert is modelled for 8-bit images only, not {self.data.dtype}")
        for t, z, c in self._planes(options):
            self.data[t, z, c] = 255 - self.data[t, z, c]

    def _add(self, options: str) -> None:
        value = _option(options, "value")
        if value is None:
            raise MacroError('fake host: "Add..." needs value=')
        for t, z, c in self._planes(options):
            plane = self.data[t, z, c].astype(np.float64) + value
            self.data[t, z, c] = self._store(plane)

    def _store(self, plane: np.ndarray) -> np.ndarray:
        bounds = _INT_RANGE.get(self.data.dtype)
        if bounds is None:
            return plane.astype(self.data.dtype)
        return np.clip(np.floor(plane + 0.5), *bounds).astype(self.data.dtype)

    def _median(self, options: str) -> None:
        from scipy.ndimage import median_filter

        radius = _option(options, "radius")
        if radius is None or radius <= 0:
            raise MacroError('fake host: "Median..." needs a positive radius=')
        footprint = imagej_circular_kernel(radius)
        for t, z, c in self._planes(options):
            self.data[t, z, c] = median_filter(self.data[t, z, c], footprint=footprint, mode="nearest")

    def _mask(self, options: str) -> None:
        if self.threshold is None:
            raise MacroError("fake host: Convert to Mask without setThreshold is not modelled")
        if not (_keyword(options, "black") or self.black_background):
            raise MacroError("fake host: only the black-background Convert to Mask is modelled")
        low, high = self.threshold
        inside = (self.data >= low) & (self.data <= high)
        self.data = np.where(inside, 255, 0).astype(np.uint8)
        self.threshold = None

    def _to_8bit(self, _options: str) -> None:
        if self.data.dtype == np.uint8:
            return
        values = self.data.astype(np.float64)
        low, high = float(np.nanmin(values)), float(np.nanmax(values))
        span = high - low or 1.0
        self.data = np.clip(np.floor((values - low) / span * 255.0 + 0.5), 0, 255).astype(np.uint8)


__all__ = ["FakeMacroRun", "imagej_circular_kernel"]
