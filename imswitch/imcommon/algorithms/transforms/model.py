"""The transform record: a model plus everything needed to trust and place it.

A bare matrix is not enough to act on. Three things travel with it:

* **Which spaces it connects** (``source_frame`` -> ``target_frame``). A
  transform is an edge between named frames, not a property of a detector. Step
  0 uses two frames and no composition beyond :meth:`SpatialTransform.then`,
  but the field is here from the start so the frame graph can land later
  without a file migration.
* **Residuals.** A transform with no stated error is one nobody can trust.
  Every calibration path in this module reports them.
* **The acquisition context it was measured under.** A pixel-space calibration
  is only valid for the ROI, binning and pixel size it was taken at; recording
  them is what lets a later apply detect the mismatch instead of silently
  producing an offset result.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Mapping

import numpy as np

from .base import TransformModel

__all__ = ["AcquisitionContext", "ResidualStats", "SpatialTransform", "calibrated_domain", "canonical_direction",
           "inverse_quality", "inverse_quality_text"]


def canonical_direction(moving_unit: str, reference_unit: str) -> str:
    """Which way a calibration between two images is fitted:
    ``"moving->reference"`` or ``"reference->moving"``.

    The one rule (the Transform Calibration panel, the bead calibration and
    its command line all ask this function): when exactly one side is a
    detector's pixel frame (unit ``px``) and the other a physical frame
    (scanner or stage µm), the calibration is fitted **pixels -> physical
    units**, whichever slot each image is in. When both are pixel frames
    (two cameras, camera <-> SLM) or both physical, there is no natural
    order and it is fitted Moving -> Reference. Either way the result is
    one calibration, used from either side; the fitted direction is only
    how it is stored (and the unit of its residuals: the target side's).
    """
    moving_px = str(moving_unit or "px") == "px"
    reference_px = str(reference_unit or "px") == "px"
    if reference_px and not moving_px:
        return "reference->moving"
    return "moving->reference"



def calibrated_domain(transform: "SpatialTransform") -> tuple[np.ndarray, np.ndarray] | None:
    """``(low, high)`` of the source points the transform was calibrated
    on: a model's own ``domain_min``/``domain_max`` (a polynomial: the
    pairs' bounding box), else the source image (pixel centres
    ``0 .. shape - 1``) when the source side is pixels and its shape is
    recorded; ``None`` when nothing says."""
    model = transform.model
    low, high = getattr(model, "domain_min", None), getattr(model, "domain_max", None)
    if low is not None and high is not None:
        return np.asarray(low, dtype=np.float64), np.asarray(high, dtype=np.float64)
    shape = transform.source_context.image_shape
    if shape is not None and transform.source_units == "px" and transform.ndim == 2:
        return np.zeros(2), np.asarray(shape[-2:], dtype=np.float64) - 1.0
    return None


def inverse_quality(transform: "SpatialTransform") -> dict[str, Any]:
    """Whether ``transform.inverse()`` undoes ``transform``, in words a
    record can carry.

    ``{"kind": "exact"}`` for a closed-form inverse (affine family);
    ``{"kind": "solved", "unit": <source unit>, "domain": [low, high]}`` for
    an exact inverse solved numerically (a polynomial: Newton on the fitted
    model, to solver precision, answering only inside the calibrated
    field); ``{"kind": "none", "reason": ...}`` when there is no exact
    inverse -- the mapping folds inside its calibrated field, no domain is
    recorded to solve it on, or the model only has an approximate one.
    Nothing is measured: an exact inverse has no error to report.
    """
    model = transform.model
    if model.has_analytic_inverse:
        return {"kind": "exact"}
    try:
        inverse = model.inverse()
    except (ValueError, ArithmeticError, np.linalg.LinAlgError) as error:
        return {"kind": "none", "reason": str(error)}
    if not model.has_exact_inverse:
        return {"kind": "none", "reason": f"the {model.kind} model has only an approximate inverse"}
    quality: dict[str, Any] = {"kind": "solved", "unit": transform.source_units}
    domain = getattr(inverse, "domain", None)
    if domain is None:
        domain = calibrated_domain(transform)
    if domain is not None:
        quality["domain"] = [np.asarray(domain[0]).tolist(), np.asarray(domain[1]).tolist()]
    return quality


def inverse_quality_text(quality: Mapping[str, Any] | None) -> str:
    """``"Inverse: exact"``, ``"Inverse: exact inside the calibrated field
    (solved numerically)"`` or ``"Inverse: not available (<reason>)"``."""
    quality = dict(quality or {})
    kind = quality.get("kind")
    if kind == "exact":
        return "Inverse: exact"
    if kind == "solved":
        return "Inverse: exact inside the calibrated field (solved numerically)"
    return f"Inverse: not available ({quality.get('reason') or 'unknown'})"


@dataclass(frozen=True)
class ResidualStats:
    """How well the fitted model actually reproduced its correspondences."""

    n_points: int
    n_inliers: int
    mean: float
    median: float
    max: float
    rms: float
    threshold: float | None = None
    unit: str = "px"

    @classmethod
    def from_residuals(
        cls,
        residuals: Any,
        *,
        inliers: Any = None,
        threshold: float | None = None,
        unit: str = "px",
    ) -> "ResidualStats":
        values = np.asarray(residuals, dtype=np.float64).reshape(-1)
        if values.size == 0:
            raise ValueError("cannot summarize an empty residual array")
        n_inliers = (
            int(values.size)
            if inliers is None
            else int(np.count_nonzero(np.asarray(inliers, dtype=bool)))
        )
        return cls(
            n_points=int(values.size),
            n_inliers=n_inliers,
            mean=float(np.mean(values)),
            median=float(np.median(values)),
            max=float(np.max(values)),
            rms=float(np.sqrt(np.mean(values**2))),
            threshold=None if threshold is None else float(threshold),
            unit=str(unit),
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "n_points": self.n_points,
            "n_inliers": self.n_inliers,
            "mean": self.mean,
            "median": self.median,
            "max": self.max,
            "rms": self.rms,
            "unit": self.unit,
        }
        if self.threshold is not None:
            data["threshold"] = self.threshold
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResidualStats":
        return cls(
            n_points=int(data["n_points"]),
            n_inliers=int(data.get("n_inliers", data["n_points"])),
            mean=float(data["mean"]),
            median=float(data["median"]),
            max=float(data["max"]),
            rms=float(data["rms"]),
            threshold=(
                None if data.get("threshold") is None else float(data["threshold"])
            ),
            unit=str(data.get("unit", "px")),
        )

    def summary(self) -> str:
        """One line, in the terms a person judging a calibration cares about."""
        text = (
            f"mean {self.mean:.3f} {self.unit}, median {self.median:.3f} "
            f"{self.unit}, max {self.max:.3f} {self.unit}, "
            f"RMS {self.rms:.3f} {self.unit}"
        )
        return f"{text} ({self.n_inliers}/{self.n_points} inliers)"


@dataclass(frozen=True)
class AcquisitionContext:
    """What the rig was doing when this calibration was measured.

    Every field is optional -- a file-loaded calibration may know none of them
    -- but each one that *is* known lets a later apply verify it still holds.
    """

    detector: str | None = None
    image_shape: tuple[int, ...] | None = None
    roi: tuple[int, int, int, int] | None = None
    binning: int | None = None
    pixel_size_um: tuple[float, ...] | None = None
    objective: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = dict(self.extra)
        if self.detector is not None:
            data["detector"] = self.detector
        if self.image_shape is not None:
            data["image_shape"] = list(self.image_shape)
        if self.roi is not None:
            data["roi"] = list(self.roi)
        if self.binning is not None:
            data["binning"] = self.binning
        if self.pixel_size_um is not None:
            data["pixel_size_um"] = list(self.pixel_size_um)
        if self.objective is not None:
            data["objective"] = self.objective
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "AcquisitionContext":
        if not data:
            return cls()
        known = {
            "detector",
            "image_shape",
            "roi",
            "binning",
            "pixel_size_um",
            "objective",
        }
        return cls(
            detector=(
                None if data.get("detector") is None else str(data["detector"])
            ),
            image_shape=(
                None
                if data.get("image_shape") is None
                else tuple(int(v) for v in data["image_shape"])
            ),
            roi=(
                None
                if data.get("roi") is None
                else tuple(int(v) for v in data["roi"])  # type: ignore[misc]
            ),
            binning=(None if data.get("binning") is None else int(data["binning"])),
            pixel_size_um=(
                None
                if data.get("pixel_size_um") is None
                else tuple(float(v) for v in data["pixel_size_um"])
            ),
            objective=(
                None if data.get("objective") is None else str(data["objective"])
            ),
            extra={key: value for key, value in data.items() if key not in known},
        )


@dataclass(frozen=True)
class SpatialTransform:
    """A model, the frames it connects, and the evidence behind it."""

    model: TransformModel
    source_frame: str = "source"
    target_frame: str = "target"
    units: str = "px"
    source_context: AcquisitionContext = field(default_factory=AcquisitionContext)
    target_context: AcquisitionContext = field(default_factory=AcquisitionContext)
    residuals: ResidualStats | None = None
    provenance: Mapping[str, Any] = field(default_factory=dict, compare=False)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )

    def __post_init__(self) -> None:
        if not isinstance(self.model, TransformModel):
            raise TypeError(
                f"model must be a TransformModel, got {type(self.model).__name__}"
            )
        if self.source_frame == self.target_frame:
            raise ValueError(
                f"source and target frame must differ, both are "
                f"{self.source_frame!r}"
            )

    @property
    def kind(self) -> str:
        return self.model.kind

    @property
    def ndim(self) -> int:
        return self.model.ndim

    def map_points(self, points: Any) -> np.ndarray:
        """Forward, as stored (prefer :meth:`map`, which needs no knowledge
        of the stored direction)."""
        return self.model.map_points(points)

    def _direction(self, from_frame: str | None, to_frame: str | None) -> bool:
        """Whether ``from_frame`` / ``to_frame`` ask for the inverse."""
        frames = (self.source_frame, self.target_frame)
        for given in (from_frame, to_frame):
            if given is not None and str(given) not in frames:
                raise ValueError(f"this calibration connects {frames[0]} ⇄ {frames[1]}, not {given}")
        if from_frame is not None and to_frame is not None and str(from_frame) == str(to_frame):
            raise ValueError(f"from and to are both {from_frame}")
        if from_frame is None and to_frame is None:
            raise ValueError(f"say which side the points are on: from_frame={frames[0]!r} or {frames[1]!r}")
        return (from_frame is not None and str(from_frame) == self.target_frame) or \
            (to_frame is not None and str(to_frame) == self.source_frame)

    def oriented(self, *, from_frame: str | None = None, to_frame: str | None = None) -> "SpatialTransform":
        """This calibration as a record mapping ``from_frame`` -> ``to_frame``
        (itself, or its :meth:`inverse`)."""
        return self.inverse() if self._direction(from_frame, to_frame) else self

    def map(self, points: Any, *, from_frame: str | None = None, to_frame: str | None = None) -> np.ndarray:
        """Map points between the two frames this calibration connects,
        whichever way it is stored: name the side they are on
        (``from_frame``) or the side wanted (``to_frame``). Both directions
        follow the same rules: a calibration valid only on its field refuses
        points outside it (:class:`~.base.OutsideCalibratedField`), either way."""
        model = self._inverse_model() if self._direction(from_frame, to_frame) else self.model
        return model.map_points(points)

    def map_masked(self, points: Any, *, from_frame: str | None = None, to_frame: str | None = None,
                   extrapolate: bool = False) -> tuple[np.ndarray, np.ndarray]:
        """:meth:`map` that flags the points it cannot answer (outside the
        calibrated field) instead of raising: ``(mapped, valid)``."""
        model = self._inverse_model() if self._direction(from_frame, to_frame) else self.model
        return model.map_points_masked(points, extrapolate=extrapolate)

    def map_boxes(self, boxes: Any, *, from_frame: str | None = None,
                  to_frame: str | None = None) -> tuple[np.ndarray, np.ndarray]:
        """``(N, 4)`` boxes ``(y0, x0, y1, x1)`` -> the axis-aligned box of
        their four mapped corners, and ``valid`` (all four corners inside
        the calibrated field), in either direction."""
        boxes = np.asarray(boxes, dtype=np.float64).reshape(-1, 4)
        y0, x0, y1, x1 = boxes.T
        corners = np.concatenate([np.column_stack(c) for c in ((y0, x0), (y0, x1), (y1, x0), (y1, x1))])
        mapped, valid = self.map_masked(corners, from_frame=from_frame, to_frame=to_frame)
        count = len(boxes)
        mapped = mapped.reshape(4, count, 2)
        low, high = mapped.min(axis=0), mapped.max(axis=0)
        return np.column_stack([low, high]), valid.reshape(4, count).all(axis=0)

    def _inverse_model(self) -> TransformModel:
        cached = self.__dict__.get("_inverse_model_cache")
        if cached is None:
            cached = self.model.inverse()
            object.__setattr__(self, "_inverse_model_cache", cached)
        return cached

    @property
    def field_limited(self) -> bool:
        """Whether the calibration is valid only on its calibrated field
        (both directions: see :attr:`TransformModel.field_limited`)."""
        return bool(self.model.field_limited)

    def frames_text(self) -> str:
        """``"A ⇄ B"``: the two frames it connects, either way round."""
        return f"{self.source_frame} ⇄ {self.target_frame}"

    def as_matrix(self) -> np.ndarray | None:
        """The homogeneous matrix, or ``None`` if this model is not affine."""
        return self.model.as_matrix()

    @property
    def source_units(self) -> str:
        """The unit of the source side: ``source_context.extra["units"]``
        when recorded, else pixels (every calibration in this module maps
        pixels unless it says otherwise)."""
        return str(self.source_context.extra.get("units") or "px")

    def inverse(self) -> "SpatialTransform":
        """The target -> source transform, with frames and contexts swapped.

        ``units`` (the unit of the target side) becomes the source side's
        unit; the old target unit is kept in the new source context's
        ``extra["units"]``, so inverting twice gives the units back. The
        residuals stay those of the fit (in the unit they were measured in).
        """
        provenance = {key: value for key, value in dict(self.provenance).items()
                      if key not in ("inverted_from", "inverse")}   # "inverse": an old, ignored key
        if "inverted_from" not in dict(self.provenance):
            provenance["inverted_from"] = self.source_frame
        new_source = self.target_context
        if "units" not in new_source.extra:
            new_source = replace(new_source, extra={**dict(new_source.extra), "units": self.units})
        return replace(
            self,
            model=self._inverse_model(),
            source_frame=self.target_frame,
            target_frame=self.source_frame,
            units=self.source_units,
            source_context=new_source,
            target_context=self.source_context,
            provenance=provenance,
        )

    def inverse_quality(self) -> dict[str, Any]:
        """Whether :meth:`inverse` undoes this transform (see
        :func:`inverse_quality`). Worked out from the model, never stored: a
        ``provenance["inverse"]`` written by an earlier version (a measured
        round-trip error) is ignored."""
        return inverse_quality(self)

    def then(self, other: "SpatialTransform") -> "SpatialTransform":
        """Chain onto ``other``, giving ``self.source -> other.target``.

        All-affine chains collapse into a single matrix. That is not just an
        optimization: a composed transform that keeps its matrix can still be
        applied as a non-resampling display transform, and one that does not
        cannot.

        Residuals are deliberately dropped rather than combined. Errors do
        accumulate along a chain, but inventing a combined figure would assert
        more than is known; a composed transform reports no residual and says
        in its provenance how it was built.
        """
        if self.target_frame != other.source_frame:
            raise ValueError(
                f"cannot chain {self.source_frame!r}->{self.target_frame!r} onto "
                f"{other.source_frame!r}->{other.target_frame!r}: frames do not meet"
            )
        if self.ndim != other.ndim:
            raise ValueError(
                f"cannot chain a {self.ndim}-D transform onto a {other.ndim}-D one"
            )

        from .models.affine import AffineTransform
        from .models.composed import ComposedTransform

        first = self.model.as_matrix()
        second = other.model.as_matrix()
        if first is not None and second is not None:
            model: TransformModel = AffineTransform(second @ first)
        else:
            model = ComposedTransform([self.model, other.model])

        return SpatialTransform(
            model=model,
            source_frame=self.source_frame,
            target_frame=other.target_frame,
            units=self.units,
            source_context=self.source_context,
            target_context=other.target_context,
            residuals=None,
            provenance={
                "composed_path": [
                    self.source_frame,
                    self.target_frame,
                    other.target_frame,
                ],
                "composed_kinds": [self.kind, other.kind],
            },
        )

    def directions_text(self) -> str:
        """``"Connects detector:Camera ⇄ scanner:galvo; fitted
        detector:Camera pixels → scanner:galvo µm"``: one calibration, used
        from either side; how it is stored is a detail stated last."""
        def side(frame: str, unit: str) -> str:
            unit = "µm" if unit in ("um", "µm") else ("pixels" if unit == "px" else unit)
            return f"{frame} {unit}"

        return (f"Connects {self.frames_text()}; fitted {side(self.source_frame, self.source_units)} → "
                f"{side(self.target_frame, str(self.units))}")

    def summary(self) -> str:
        """One line describing this transform for a status bar or a log."""
        text = (
            f"{self.source_frame} -> {self.target_frame} "
            f"[{self.kind}, {self.ndim}-D, {self.units}]"
        )
        if self.residuals is not None:
            text = f"{text}  {self.residuals.summary()}"
        return text
