"""UI-neutral settings shared by MoNaLISA localization front-ends.

The current MoNaLISA lattice localizer and the uLens localizer remain separate
algorithms.  These small value objects define the common vocabulary the UI can
use now so the algorithms can be converged later without another parameter/API
rewrite.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict

#: Automatic pattern detectors (persisted values).
#: ``general`` reads any 2D lattice (rotated, sheared, staggered, hexagonal)
#: from the 2D spectrum; ``axis_aligned`` reads a rectangular grid along the
#: camera axes from two 1D projections, much faster, and falls back to
#: ``general`` when the frame shows something else.
DETECTION_GENERAL = "general"
DETECTION_AXIS_ALIGNED = "axis_aligned"
DETECTIONS = (DETECTION_GENERAL, DETECTION_AXIS_ALIGNED)
DETECTION_LABELS = {
    DETECTION_GENERAL: "General (rotated, staggered, hexagonal)",
    DETECTION_AXIS_ALIGNED: "Fast (axis-aligned grid)",
}


def normalize_detection(value) -> str:
    """Accept the persisted values, their labels and a few spoken aliases."""
    text = str(value or DETECTION_GENERAL).strip().lower()
    aliases = {
        "general": DETECTION_GENERAL, "lattice": DETECTION_GENERAL,
        "spectral": DETECTION_GENERAL, "2d": DETECTION_GENERAL,
        "axis_aligned": DETECTION_AXIS_ALIGNED, "axis-aligned": DETECTION_AXIS_ALIGNED,
        "fast": DETECTION_AXIS_ALIGNED, "projection": DETECTION_AXIS_ALIGNED,
        "rectangular": DETECTION_AXIS_ALIGNED,
    }
    if text in aliases:
        return aliases[text]
    for key, label in DETECTION_LABELS.items():
        if text == label.lower():
            return key
    raise ValueError(f"Unknown pattern detection {value!r}; use one of {DETECTIONS}")


@dataclass(frozen=True)
class PeriodPrior:
    """Expected lattice period(s), used to constrain rather than freeze a fit."""

    enabled: bool = False
    expected_x_px: float = 0.0
    expected_y_px: float = 0.0
    tolerance_fraction: float = 0.20

    def period_band_px(self) -> tuple[float, float] | None:
        if not self.enabled:
            return None
        expected = [float(v) for v in (self.expected_x_px, self.expected_y_px) if float(v) > 0]
        if not expected:
            return None
        tolerance = max(0.0, float(self.tolerance_fraction))
        low = min(expected) * max(0.0, 1.0 - tolerance)
        high = max(expected) * (1.0 + tolerance)
        if low <= 0 or high <= low:
            raise ValueError("Expected period prior must define a positive search band")
        return float(low), float(high)


@dataclass(frozen=True)
class LocalizationSettings:
    """Tuning parameters for automatic pattern localization."""

    min_period_px: float = 3.0
    max_period_px: float = 0.0  # 0 lets the localizer choose from the frame size
    num_candidate_peaks: int = 12
    min_peak_significance: float = 8.0
    period_prior: PeriodPrior = PeriodPrior()
    detection: str = DETECTION_GENERAL

    def __post_init__(self):
        object.__setattr__(self, "detection", normalize_detection(self.detection))

    def period_band_px(self) -> tuple[float, float | None]:
        prior = self.period_prior.period_band_px()
        if prior is not None:
            return prior
        low = max(float(self.min_period_px), 1e-9)
        high = float(self.max_period_px)
        return low, (high if high > 0 else None)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict | None) -> "LocalizationSettings":
        value = dict(value or {})
        prior = value.pop("period_prior", None)
        if isinstance(prior, PeriodPrior):
            period_prior = prior
        else:
            period_prior = PeriodPrior(**dict(prior or {}))
        allowed = {
            "min_period_px",
            "max_period_px",
            "num_candidate_peaks",
            "min_peak_significance",
            "detection",
        }
        kwargs = {key: value[key] for key in allowed if key in value}
        return cls(period_prior=period_prior, **kwargs)


DEFAULT_LOCALIZATION_SETTINGS = LocalizationSettings()


__all__ = [
    "DEFAULT_LOCALIZATION_SETTINGS",
    "DETECTIONS",
    "DETECTION_AXIS_ALIGNED",
    "DETECTION_GENERAL",
    "DETECTION_LABELS",
    "LocalizationSettings",
    "PeriodPrior",
    "normalize_detection",
]
