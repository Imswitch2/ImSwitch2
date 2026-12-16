"""Figure annotations of a result: text, arrows, shapes and placed scale bars.

An annotation is decoration for a figure. It is never a measurement region:
annotations live apart from ROI sets, are not listed by the ROI manager, are
not seen by any measurement, and change no data (so nothing is recorded in a
result's provenance).

Coordinates are **physical units** of the result -- its ``scale_unit``
(µm, nm, ...) or pixels when the result has no calibration -- in napari's
``(y, x)`` order, i.e. napari world coordinates of the displayed plane. A
set remembers its unit and pixel size, so loading it onto another image
converts metric units exactly and goes through the pixel size when one side
is in pixels.

Stacks: an annotation is shown on **all planes** (``plane is None``, the
default: nothing silently disappears when the slider moves) or on **one
plane** (``plane == {"Z": 3, "T": 0}``: the indices of the axes that are not
displayed).

Line widths and font sizes are in points of the exported figure; the
on-screen view approximates them (see :mod:`AnnotationLayerSync`).

Pure: no Qt, no napari.
"""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

TEXT = "text"
ARROW = "arrow"
LINE = "line"
RECTANGLE = "rectangle"
ELLIPSE = "ellipse"
POLYLINE = "polyline"
SCALEBAR = "scalebar"
KINDS = (TEXT, ARROW, LINE, RECTANGLE, ELLIPSE, POLYLINE, SCALEBAR)
KIND_LABELS = {
    TEXT: "Text",
    ARROW: "Arrow",
    LINE: "Line",
    RECTANGLE: "Rectangle",
    ELLIPSE: "Ellipse",
    POLYLINE: "Freehand",
    SCALEBAR: "Scale bar",
}

#: Schema of the JSON written by :meth:`AnnotationSet.to_dict`.
SCHEMA = "imswitch.improcess.annotations"
SCHEMA_VERSION = 1
#: Key under which a result carries its annotations: the HDF5/Zarr attribute
#: and the ``result.attrs`` / ``result.metadata`` entry read back on load.
ANNOTATIONS_KEY = "improcess_annotations"
#: In-memory attribute of a result holding its :class:`AnnotationSet`.
RESULT_ATTRIBUTE = "_improcess_annotation_set"

DEFAULT_COLOR = "#ffff00"
DEFAULT_LINE_WIDTH_PT = 1.5
DEFAULT_FONT_SIZE_PT = 10.0
MIN_FONT_SIZE_PT = 4.0
MAX_FONT_SIZE_PT = 72.0
DEFAULT_FILL_OPACITY = 0.3
DEFAULT_SCALEBAR_THICKNESS_PT = 3.0
#: Before a scale bar had a thickness of its own it was this many times its
#: line width; a file saved without the field loads with that value.
LEGACY_SCALEBAR_THICKNESS_PER_LINE_WIDTH = 2.0
MIN_SCALEBAR_THICKNESS_PT = 0.25
MAX_SCALEBAR_THICKNESS_PT = 40.0
#: An arrowhead's length and width, in pt; 0 = automatic (see ``AnnotationStyle``).
AUTO_ARROW_HEAD_PT = 0.0
MAX_ARROW_HEAD_PT = 100.0

#: Metres per unit, for exact conversion between metric units.
_METRES_PER_UNIT = {
    "m": 1.0,
    "mm": 1e-3,
    "µm": 1e-6,
    "nm": 1e-9,
    "pm": 1e-12,
}
_UNIT_ALIASES = {
    "um": "µm", "μm": "µm", "micron": "µm", "microns": "µm", "micrometer": "µm",
    "micrometre": "µm", "nanometer": "nm", "nanometre": "nm", "millimeter": "mm",
    "millimetre": "mm", "meter": "m", "metre": "m", "pixel": "px", "pixels": "px",
    "": "px", "none": "px",
}


def display_unit(unit: str | None) -> str:
    """The unit as it is written in a label (``um`` -> ``µm``)."""
    key = str(unit or "px").strip()
    return _UNIT_ALIASES.get(key.lower(), _UNIT_ALIASES.get(key, key))


def is_metric(unit: str | None) -> bool:
    return display_unit(unit) in _METRES_PER_UNIT


def format_length(value: float, unit: str | None) -> str:
    """``10 µm``, ``2.5 nm``, ``40 px``."""
    return f"{float(value):.4g} {display_unit(unit)}"


def new_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class AnnotationStyle:
    """How an annotation is drawn. Sizes are in points of the exported figure.

    ``head_length_pt`` and ``head_width_pt`` are an arrow's head, tip to base
    and across the base. 0 (:data:`AUTO_ARROW_HEAD_PT`, and what a file saved
    before the fields existed loads with) is automatic: the length follows
    the line width and the width follows the length. Any value above 0 is
    used as it is.
    """

    color: str = DEFAULT_COLOR
    line_width_pt: float = DEFAULT_LINE_WIDTH_PT
    font_size_pt: float = DEFAULT_FONT_SIZE_PT
    fill: bool = False
    fill_color: str | None = None  # None = the line colour
    fill_opacity: float = DEFAULT_FILL_OPACITY
    opacity: float = 1.0
    head_length_pt: float = AUTO_ARROW_HEAD_PT
    head_width_pt: float = AUTO_ARROW_HEAD_PT

    @classmethod
    def from_dict(cls, data: dict | None) -> "AnnotationStyle":
        data = dict(data or {})
        known = {key: data[key] for key in cls.__dataclass_fields__ if key in data}
        return cls(**known)


@dataclass
class Annotation:
    """One annotation. ``points`` are ``(y, x)`` in physical units.

    Geometry per kind: ``text`` -- one point, the centre of the text;
    ``arrow`` -- tail, head; ``line`` -- two ends; ``rectangle`` and
    ``ellipse`` -- the four corners of the (possibly rotated) box, as napari
    stores them; ``polyline`` -- its vertices (``closed`` for a polygon);
    ``scalebar`` -- the left end of the bar, whose length is ``length``.
    """

    kind: str
    points: list[tuple[float, float]]
    style: AnnotationStyle = field(default_factory=AnnotationStyle)
    text: str = ""
    id: str = field(default_factory=new_id)
    #: ``None`` = all planes; else ``{axis label: index}`` of the plane.
    plane: dict[str, int] | None = None
    visible: bool = True
    closed: bool = False
    length: float = 0.0
    thickness_pt: float = DEFAULT_SCALEBAR_THICKNESS_PT
    show_label: bool = True

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"unknown annotation kind {self.kind!r}")
        self.points = [(float(p[0]), float(p[1])) for p in self.points]
        if self.plane is not None:
            self.plane = {str(k): int(v) for k, v in dict(self.plane).items()}

    # -- serialisation --------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["points"] = [[y, x] for y, x in self.points]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Annotation":
        data = dict(data)
        style = AnnotationStyle.from_dict(data.pop("style", None))
        known = {key: data[key] for key in cls.__dataclass_fields__ if key in data and key != "style"}
        if "id" not in known or not known["id"]:
            known["id"] = new_id()
        if known.get("kind") == SCALEBAR and "thickness_pt" not in known:
            known["thickness_pt"] = style.line_width_pt * LEGACY_SCALEBAR_THICKNESS_PER_LINE_WIDTH
        return cls(style=style, **known)

    def duplicate(self, offset: tuple[float, float] = (0.0, 0.0)) -> "Annotation":
        item = copy.deepcopy(self)
        item.id = new_id()
        item.points = [(y + offset[0], x + offset[1]) for y, x in item.points]
        return item

    # -- geometry -------------------------------------------------------------

    def end_point(self) -> tuple[float, float]:
        """The right end of a scale bar (its second vertex on screen)."""
        y, x = self.points[0]
        return y, x + float(self.length)

    def scaled(self, factor_y: float, factor_x: float) -> "Annotation":
        item = copy.deepcopy(self)
        item.points = [(y * factor_y, x * factor_x) for y, x in item.points]
        item.length = float(item.length) * factor_x
        return item

    def on_plane(self, plane: dict[str, int] | None) -> bool:
        if self.plane is None:
            return True
        plane = plane or {}
        return all(int(plane.get(axis, -1)) == int(index) for axis, index in self.plane.items())

    def summary(self, unit: str | None = None) -> str:
        label = KIND_LABELS.get(self.kind, self.kind)
        if self.kind == TEXT:
            return f"{label}: {self.text or '(empty)'}"
        if self.kind == SCALEBAR:
            return f"{label}: {format_length(self.length, unit)}"
        return label

    def plane_text(self) -> str:
        if self.plane is None:
            return "All planes"
        return ", ".join(f"{axis}={index}" for axis, index in self.plane.items()) or "This plane"


@dataclass
class AnnotationSet:
    """The annotations of one result, in drawing order (last on top)."""

    items: list[Annotation] = field(default_factory=list)
    unit: str = "px"
    #: ``(y, x)`` physical size of one pixel of the image they were drawn on.
    pixel_size: tuple[float, float] | None = None
    #: Labels of the two displayed axes the annotations belong to.
    plane_axes: tuple[str, str] = ("Y", "X")

    def __post_init__(self):
        self.unit = display_unit(self.unit)
        if self.pixel_size is not None:
            self.pixel_size = (float(self.pixel_size[0]), float(self.pixel_size[1]))
        self.plane_axes = tuple(str(axis) for axis in self.plane_axes)

    def __len__(self) -> int:
        return len(self.items)

    def __iter__(self):
        return iter(self.items)

    def find(self, item_id: str) -> Annotation | None:
        return next((item for item in self.items if item.id == item_id), None)

    def index_of(self, item_id: str) -> int:
        for index, item in enumerate(self.items):
            if item.id == item_id:
                return index
        return -1

    def visible_on(self, plane: dict[str, int] | None) -> list[Annotation]:
        return [item for item in self.items if item.visible and item.on_plane(plane)]

    def copy(self) -> "AnnotationSet":
        return copy.deepcopy(self)

    # -- serialisation --------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "schema_version": SCHEMA_VERSION,
            "unit": self.unit,
            "pixel_size": list(self.pixel_size) if self.pixel_size is not None else None,
            "plane_axes": list(self.plane_axes),
            "items": [item.to_dict() for item in self.items],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AnnotationSet":
        if not isinstance(data, dict):
            raise ValueError("not an annotation set")
        if data.get("schema") not in (None, SCHEMA):
            raise ValueError(f"not an annotation file (schema {data.get('schema')!r})")
        if int(data.get("schema_version", SCHEMA_VERSION)) > SCHEMA_VERSION:
            raise ValueError("this annotation file was written by a newer ImSwitch")
        pixel_size = data.get("pixel_size")
        return cls(
            items=[Annotation.from_dict(item) for item in data.get("items") or ()],
            unit=str(data.get("unit") or "px"),
            pixel_size=tuple(pixel_size) if pixel_size else None,
            plane_axes=tuple(data.get("plane_axes") or ("Y", "X")),
        )

    def to_json(self, **kwargs) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, **kwargs)

    @classmethod
    def from_json(cls, text: str) -> "AnnotationSet":
        return cls.from_dict(json.loads(text))

    # -- units ----------------------------------------------------------------

    def converted(self, unit: str, pixel_size: tuple[float, float] | None) -> "AnnotationSet":
        """This set in ``unit`` on an image whose pixels are ``pixel_size``.

        Metric to metric is exact. Pixels to physical multiplies by the target
        pixel size; physical to pixels divides by the pixel size the set was
        drawn on (or, failing that, by the target's). Anything else (two
        non-metric, non-pixel units) is left as it is.
        """
        target = display_unit(unit)
        source = self.unit
        factor_y = factor_x = 1.0
        if source == target:
            pass
        elif is_metric(source) and is_metric(target):
            factor_y = factor_x = _METRES_PER_UNIT[source] / _METRES_PER_UNIT[target]
        elif source == "px" and is_metric(target) and pixel_size is not None:
            factor_y, factor_x = (float(v) for v in pixel_size)
        elif is_metric(source) and target == "px":
            reference = self.pixel_size or pixel_size
            if reference is not None:
                factor_y, factor_x = (1.0 / float(v) for v in reference)
        out = AnnotationSet(
            items=[item.scaled(factor_y, factor_x) for item in self.items],
            unit=target,
            pixel_size=tuple(pixel_size) if pixel_size is not None else self.pixel_size,
            plane_axes=self.plane_axes,
        )
        return out


# ---------------------------------------------------------------------------
# a result's annotations
# ---------------------------------------------------------------------------


def _result_unit_and_pixel(result) -> tuple[str, tuple[float, float] | None, tuple[str, str]]:
    labels = list(getattr(result, "axis_labels", None) or [])
    scales = list(getattr(result, "axis_scales", None) or [])
    unit = display_unit(getattr(result, "scale_unit", "px"))
    pixel = (float(scales[-2]), float(scales[-1])) if len(scales) >= 2 else None
    axes = (str(labels[-2]), str(labels[-1])) if len(labels) >= 2 else ("Y", "X")
    return unit, pixel, axes


def _stored_payload(result):
    for source in (getattr(result, "metadata", None), getattr(result, "attrs", None)):
        if isinstance(source, dict) and source.get(ANNOTATIONS_KEY):
            return source[ANNOTATIONS_KEY]
    return None


def annotations_of(result, *, create: bool = True) -> AnnotationSet | None:
    """The :class:`AnnotationSet` of ``result``.

    Read, the first time, from what a loaded file carried (``attrs`` /
    ``metadata`` under :data:`ANNOTATIONS_KEY`); otherwise a new empty set in
    the result's unit when ``create``. A result that cannot hold an attribute
    gets ``None``.
    """
    if result is None:
        return None
    existing = getattr(result, RESULT_ATTRIBUTE, None)
    if isinstance(existing, AnnotationSet):
        return existing
    unit, pixel, axes = _result_unit_and_pixel(result)
    loaded = None
    payload = _stored_payload(result)
    if payload is not None:
        try:
            data = json.loads(payload) if isinstance(payload, (str, bytes)) else payload
            loaded = AnnotationSet.from_dict(data).converted(unit, pixel)
        except (ValueError, TypeError, KeyError):
            loaded = None
    if loaded is None:
        if not create:
            return None
        loaded = AnnotationSet(unit=unit, pixel_size=pixel, plane_axes=axes)
    try:
        setattr(result, RESULT_ATTRIBUTE, loaded)
    except Exception:
        return None
    return loaded


def attach_annotations(result, annotation_set: AnnotationSet) -> None:
    setattr(result, RESULT_ATTRIBUTE, annotation_set)


def annotations_payload(result) -> dict | None:
    """What a writer stores for ``result`` (None when it has no annotations)."""
    annotation_set = getattr(result, RESULT_ATTRIBUTE, None)
    if isinstance(annotation_set, AnnotationSet):
        return annotation_set.to_dict() if len(annotation_set) else None
    payload = _stored_payload(result)
    if payload is None:
        return None
    try:
        return json.loads(payload) if isinstance(payload, (str, bytes)) else dict(payload)
    except (ValueError, TypeError):
        return None


__all__ = [
    "ANNOTATIONS_KEY",
    "ARROW",
    "AUTO_ARROW_HEAD_PT",
    "Annotation",
    "AnnotationSet",
    "AnnotationStyle",
    "ELLIPSE",
    "KINDS",
    "KIND_LABELS",
    "LINE",
    "MAX_ARROW_HEAD_PT",
    "MAX_FONT_SIZE_PT",
    "MIN_FONT_SIZE_PT",
    "POLYLINE",
    "RECTANGLE",
    "SCALEBAR",
    "TEXT",
    "annotations_of",
    "annotations_payload",
    "attach_annotations",
    "display_unit",
    "format_length",
    "is_metric",
]
