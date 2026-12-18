"""A readable summary of what a measurement file says, for the Metadata panel.

:mod:`.metadata_tree` walks any container and stays layout-agnostic. This
module is the other half: it *knows* the layouts ImSwitch writes and turns the
detached tree into cards that answer questions -- when was this recorded, at
what pixel size, which lasers at what power, how was the stage scanned, what
was done to a processed result and from which recording.

Everything here works on the :class:`~.metadata_tree.MetadataNode` tree the
panel already holds, so no file is opened again. A reader recognises a layout
(:func:`recognise`); a file it does not know gets no summary at all, and the
panel shows the raw tree as before. Adding a layout is one new reader in
:data:`READERS`.

Rules every reader follows:

* every value keeps the raw key(s) it came from and where they sit in the raw
  tree, so the panel can jump from a summary value to its attribute;
* a value that is absent says ``not recorded``; a unit is shown only when the
  file records it or the documented file format fixes it;
* the keys a card used are tracked, and every key no card used is listed under
  *Other*, so nothing is hidden;
* a malformed value degrades its cell to the raw text; a card that fails
  becomes an error note and its keys fall to *Other*. Nothing raises.

Qt-free: the widget only renders what this module returns.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np

from imswitch.improcess.model.metadata_tree import (
    KIND_ARRAY,
    KIND_ATTRIBUTE,
    KIND_GROUP,
    KIND_INFO,
    RECORDING_METADATA_PATH,
    MetadataNode,
    format_metadata_value,
)


NOT_RECORDED = "not recorded"

#: Prefix ImSwitch puts before a value HDF5 cannot hold natively (a dict, a
#: ragged list), JSON-encoded behind it (``imcommon.model.SharedAttributes``).
_JSON_ATTR_PREFIX = "__imswitch_json__:"

#: Key families ImSwitch writes on a recording. A data item carrying one of
#: these is an ImSwitch recording.
_IMSWITCH_KEY = re.compile(
    r"^(recording:|acquisition:|AcquisitionLayout:|notes:|"
    r"(Detector|Laser|Positioner|ScanStage|ScanTTL|Rec|Participants|SLM|FocusLock|SetupMode|"
    r"MS-RESOLFT_\w+|LSXYR_\w+):)"
)

_UNIT_NAMES = {
    "um": "µm", "µm": "µm", "micrometer": "µm", "micrometre": "µm", "micron": "µm",
    "nm": "nm", "nanometer": "nm", "nanometre": "nm",
    "mm": "mm", "millimeter": "mm", "millimetre": "mm",
    "s": "s", "second": "s", "seconds": "s", "ms": "ms", "millisecond": "ms",
}

_SCAN_PANELS = {
    "ScanControllerAdvanced": "Advanced scan",
    "ScanControllerExpert": "Expert scan",
    "ScanControllerMoNaLISA": "MoNaLISA scan",
    "ScanControllerSimpleMoNaLISA": "MoNaLISA scan (simple)",
    "ScanControllerPointScan": "Point scan",
    "ScanControllerSimplePointScan": "Point scan (simple)",
    "TriggerScopeRasterController": "TriggerScope raster scan",
}


# --- the model --------------------------------------------------------------


@dataclass(frozen=True)
class SummaryCell:
    """One value: what is shown, what it came from, and where that sits.

    ``keys`` are the attribute names behind the value (the cell's tooltip);
    ``paths`` are their paths in the raw metadata tree (*Show in All
    metadata*). ``missing`` marks a value the file does not record.
    """

    text: str
    raw: Any = None
    keys: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    missing: bool = False
    #: ``ok`` (complete, verified), ``warn`` (stopped early, assumed, not
    #: verified) or ``""``; a missing value is always shown as missing.
    status: str = ""
    #: A laser's wavelength in nm, for a colour swatch, and where it came from.
    wavelength_nm: float | None = None
    note: str = ""
    #: A small qualifier shown after the value in a lighter tone (``follows
    #: Live``, ``assumed``); part of the value in plain text.
    secondary: str = ""

    @property
    def full_text(self) -> str:
        """The value with its qualifier, as plain text shows it."""
        return f"{self.text} ({self.secondary})" if self.secondary else self.text

    @property
    def tooltip(self) -> str:
        lines = []
        if self.keys:
            label = "Key" if len(self.keys) == 1 else "Keys"
            lines.append(f"{label}: " + ", ".join(self.keys))
        if self.missing and self.keys:
            lines.append("Not in this file.")
        if self.note:
            lines.append(self.note)
        return "\n".join(lines)


@dataclass
class SummaryTable:
    """A table of one kind of thing (lasers, axes, detectors...)."""

    columns: list[str]
    rows: list[list[SummaryCell]] = field(default_factory=list)


@dataclass
class SummaryCard:
    """A titled group: label/value ``fields``, then ``tables``, then ``notes``."""

    title: str
    fields: list[tuple[str, SummaryCell]] = field(default_factory=list)
    tables: list[SummaryTable] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str = ""
    #: Semantic icon id (see :data:`CARD_ICONS`).
    icon: str = ""
    #: A scan's field, for a raster glyph: ``{"fast": (axis, length, pixels),
    #: "slow": (...), "unit": str}`` -- only from recorded numbers.
    raster: dict | None = None

    def is_empty(self) -> bool:
        return not (self.fields or any(t.rows for t in self.tables) or self.notes or self.error)

    def cells(self) -> Iterable[SummaryCell]:
        for _label, cell in self.fields:
            yield cell
        for table in self.tables:
            for row in table.rows:
                yield from row


@dataclass
class SummarySection:
    """The cards of one recording (one detector of a file, or one original
    recording of a processed result). ``keys`` is every key the recording
    has; ``consumed`` the ones a card used -- the rest are in *Other*."""

    label: str
    heading: str
    cards: list[SummaryCard] = field(default_factory=list)
    keys: tuple[str, ...] = ()
    consumed: frozenset[str] = frozenset()
    other: tuple[str, ...] = ()


@dataclass
class MetadataSummary:
    """What the Summary tab shows for one source.

    ``cards`` describe the source itself (a result's Image and Processing);
    ``sections`` are recordings to choose between (``selector_label`` names
    them: *Detector* in a multi-detector file, *Recording* for a result made
    from several). ``default_section`` is the one shown first.
    """

    reader: str
    title: str
    cards: list[SummaryCard] = field(default_factory=list)
    sections: list[SummarySection] = field(default_factory=list)
    selector_label: str = ""
    default_section: int = 0
    notes: list[str] = field(default_factory=list)
    keys: tuple[str, ...] = ()
    consumed: frozenset[str] = frozenset()
    other: tuple[str, ...] = ()


# --- values -------------------------------------------------------------------


def _plain(value: Any) -> Any:
    """Bytes as text, numpy scalars as Python, ImSwitch's JSON text decoded."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    elif isinstance(value, np.generic):
        value = value.item()
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
    if isinstance(value, str) and value.startswith(_JSON_ATTR_PREFIX):
        try:
            return json.loads(value[len(_JSON_ATTR_PREFIX):])
        except (TypeError, ValueError):
            return value
    return value


def _number(value: Any) -> float | None:
    value = _plain(value)
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, np.ndarray) and value.size == 1 and value.dtype.kind in "iuf":
        return float(value.reshape(-1)[0])
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _int(value: Any) -> int | None:
    number = _number(value)
    if number is None or not math.isfinite(number) or number != int(number):
        return None
    return int(number)


def _numbers(value: Any) -> list[float] | None:
    """A flat list of numbers; ``[[0.0], [1.0]]`` counts as ``[0.0, 1.0]``."""
    value = _plain(value)
    if isinstance(value, np.ndarray):
        if value.dtype.kind not in "iuf" or value.size == 0:
            return None
        return [float(item) for item in value.reshape(-1)]
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            if isinstance(item, (list, tuple, np.ndarray)):
                inner = _numbers(item)
                if inner is None or len(inner) != 1:
                    return None
                out.append(inner[0])
                continue
            number = _number(item)
            if number is None:
                return None
            out.append(number)
        return out or None
    return None


def _texts(value: Any) -> list[str] | None:
    value = _plain(value)
    if isinstance(value, np.ndarray):
        value = value.tolist()
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(_plain(item)) for item in value]
    return None


def _bool(value: Any) -> bool | None:
    value = _plain(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, np.ndarray) and value.size == 1 and value.dtype.kind == "b":
        return bool(value.reshape(-1)[0])
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return None


def _text(value: Any) -> str | None:
    value = _plain(value)
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return format_metadata_value(value, 200)


def format_number(value: float) -> str:
    if not math.isfinite(value):
        return "NaN" if math.isnan(value) else ("∞" if value > 0 else "-∞")
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.6g}"


def unit_name(unit: Any) -> str:
    text = (_text(unit) or "").strip()
    return _UNIT_NAMES.get(text.lower(), text)


def _with_unit(number: float, unit: str) -> str:
    text = format_number(number)
    if not unit:
        return text
    return f"{text}{unit}" if unit == "%" else f"{text} {unit}"


def raw_text(value: Any) -> str:
    """How the raw tree would show ``value``: the fallback for anything odd."""
    try:
        return format_metadata_value(_plain(value), 200)
    except Exception:  # pragma: no cover - format_metadata_value is defensive
        return repr(value)[:200]


def _humanize(name: str) -> str:
    text = name.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else name


# --- flat attributes with their places in the raw tree -------------------------


@dataclass
class Attrs:
    """A recording's flat attributes (``Category:Sub`` keys, as ImProcess's
    ``DataObj.attrs`` has them) and the raw-tree path of each."""

    values: dict[str, Any] = field(default_factory=dict)
    paths: dict[str, str] = field(default_factory=dict)
    #: The decoded participants block of this recording (set by the reader).
    participants: dict | None = None

    def add(self, key: str, value: Any, path: str = "") -> None:
        self.values[key] = value
        if path:
            self.paths[key] = path

    def __contains__(self, key: str) -> bool:
        return key in self.values

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def keys(self) -> list[str]:
        return list(self.values)

    def plain(self) -> dict[str, Any]:
        return {key: _plain(value) for key, value in self.values.items()}


class _Card:
    """Builds one card, recording which keys it used."""

    def __init__(self, title: str, attrs: Attrs):
        self.card = SummaryCard(title)
        self.attrs = attrs
        self.used: set[str] = set()

    # cells
    def cell(self, text: str, keys: Sequence[str] = (), raw: Any = None, *, missing: bool = False,
             **extra: Any) -> SummaryCell:
        return _attrs_cell(self.attrs, text, keys, raw, missing=missing, used=self.used, **extra)

    def missing(self, *keys: str) -> SummaryCell:
        return self.cell(NOT_RECORDED, keys, missing=True)

    def value(self, key: str, formatter: Callable[[Any], str | None] | None = None) -> SummaryCell:
        """The cell for ``key``: formatted, the raw text when the formatter
        cannot read it, ``not recorded`` when absent."""
        if key not in self.attrs:
            return self.missing(key)
        raw = self.attrs.get(key)
        text = None
        if formatter is not None:
            try:
                text = formatter(raw)
            except Exception:
                text = None
        if text is None:
            text = raw_text(raw)
        return self.cell(text, (key,), raw)

    def number(self, key: str, unit: str = "") -> SummaryCell:
        return self.value(key, lambda raw: _with_unit(_number(raw), unit) if _number(raw) is not None else None)

    # content
    def field(self, label: str, cell: SummaryCell) -> None:
        self.card.fields.append((label, cell))

    def field_if(self, label: str, key: str, formatter=None) -> None:
        """Add the field only when ``key`` is recorded."""
        if key in self.attrs:
            self.field(label, self.value(key, formatter))


def _attrs_cell(attrs: Attrs, text: str, keys: Sequence[str] = (), raw: Any = None, *, missing: bool = False,
                used: set | None = None, **extra: Any) -> SummaryCell:
    keys = tuple(key for key in keys if key)
    if not missing and used is not None:
        used.update(key for key in keys if key in attrs)
    paths = tuple(attrs.paths[key] for key in keys if key in attrs.paths)
    return SummaryCell(text=text, raw=raw, keys=keys, paths=paths, missing=missing, **extra)


#: Card title -> semantic icon id; the panel maps ids to its icon set.
CARD_ICONS = {
    "Acquisition": "acquisition",
    "Image": "image",
    "Scan": "scan",
    "Took part": "took-part",
    "Lasers": "lasers",
    "SLM": "slm",
    "Focus lock": "focus-lock",
    "Setup mode": "setup-mode",
    "Processing": "processing",
    "Detectors": "detectors",
    "Stage and positioners": "stage",
    "Recording": "recording",
    "Other": "other",
    "Other (this result)": "other",
}


def _build(title: str, attrs: Attrs, builder: Callable[[_Card], None], used: set[str]) -> SummaryCard | None:
    """Run ``builder``; a failure becomes an error note, its keys unused."""
    card = _Card(title, attrs)
    try:
        builder(card)
    except Exception as exc:  # noqa: BLE001 - never into the GUI
        return SummaryCard(title, icon=CARD_ICONS.get(title, ""),
                           error=f"Could not summarise this card ({type(exc).__name__}: {exc}); "
                                 "its values are listed under Other and in All metadata.")
    if card.card.is_empty():
        return None
    card.card.icon = CARD_ICONS.get(title, "")
    used.update(card.used)
    return card.card


# --- the tree -------------------------------------------------------------------


class _Tree:
    """Index of a detached metadata tree by path."""

    def __init__(self, root: MetadataNode):
        self.root = root
        self.by_path: dict[str, MetadataNode] = {}
        self.parent: dict[str, str] = {}
        stack = [(root, None)]
        while stack:
            node, parent = stack.pop()
            if node.path not in self.by_path:
                self.by_path[node.path] = node
                if parent is not None:
                    self.parent[node.path] = parent.path
            stack.extend((child, node) for child in node.children)

    def file_format(self) -> str:
        node = self.by_path.get("File/format")
        return str(node.value) if node is not None and node.value is not None else ""

    def file_name(self) -> str:
        node = self.by_path.get("File/path")
        if node is not None and node.value:
            return Path(str(node.value)).name
        return self.root.name

    def root_attributes(self) -> list[MetadataNode]:
        return [child for child in self.root.children if child.kind == KIND_ATTRIBUTE]

    def arrays(self) -> list[MetadataNode]:
        return [node for node in self.by_path.values() if node.kind == KIND_ARRAY]


def _attribute_children(node: MetadataNode | None) -> list[MetadataNode]:
    if node is None:
        return []
    return [child for child in node.children if child.kind == KIND_ATTRIBUTE]


def _flatten_metadata_group(group: MetadataNode, prefix: tuple[str, ...], attrs: Attrs) -> None:
    """``metadata/Category/@rest`` back to ``Category:rest``, as DataObj does."""
    for child in group.children:
        if child.kind == KIND_ATTRIBUTE:
            attrs.add(":".join((*prefix, child.name)), child.value, child.path)
        elif child.kind == KIND_GROUP:
            _flatten_metadata_group(child, (*prefix, child.name), attrs)


def _parse_array_detail(detail: str) -> tuple[tuple[int, ...] | None, str]:
    """``"(4, 200, 200) uint16"`` -> ``((4, 200, 200), "uint16")``."""
    match = re.match(r"^\(([\d,\s]*)\)\s*(.*)$", detail or "")
    if not match:
        return None, ""
    shape = tuple(int(part) for part in match.group(1).replace(" ", "").split(",") if part)
    return shape, match.group(2).strip()


@dataclass
class _DataItem:
    """One data array of a file, with the flat attributes ImProcess reads for it."""

    label: str
    array: MetadataNode
    attrs: Attrs
    own_keys: tuple[str, ...]
    shape: tuple[int, ...] | None
    dtype: str
    #: Axes and pixel sizes a container states outside the attributes (an
    #: OME-TIFF's series axes and ``PhysicalSize*``): ``{"labels", "label_keys", "scales"}``.
    image: dict | None = None


def _data_items(tree: _Tree) -> list[_DataItem]:
    """Every data array and its attributes: the file root's, the enclosing
    group's, the array's own and its group's ``metadata/`` subtree flattened
    -- the same precedence as :class:`~.DataObj.DataObj`. A lower-precedence
    attribute shadowed by a higher one keeps a suffixed name, so every
    attribute is accounted for."""
    items = []
    root_attrs = tree.root_attributes()
    for array in sorted(tree.arrays(), key=lambda node: node.path.replace("/", "\0")):
        parent_path = tree.parent.get(array.path, "")
        parent = tree.by_path.get(parent_path)
        siblings = {child.name: child for child in (parent.children if parent else ())}
        data = siblings.get("data")
        if data is not None and data.kind == KIND_ARRAY and array is not data:
            continue    # frames_committed / stream_complete beside a detector's data
        layers: list[tuple[str, list[tuple[str, Any, str]]]] = []
        layers.append(("file root", [(node.name, node.value, node.path) for node in root_attrs]))
        if parent is not None and parent is not tree.root:
            layers.append(("group", [(node.name, node.value, node.path) for node in _attribute_children(parent)]))
        own = [(node.name, node.value, node.path) for node in _attribute_children(array)]
        metadata = siblings.get("metadata")
        if metadata is not None and metadata.kind == KIND_GROUP:
            flat = Attrs()
            _flatten_metadata_group(metadata, (), flat)
            own += [(key, flat.values[key], flat.paths.get(key, "")) for key in flat.values]
        layers.append(("", own))
        attrs = Attrs()
        own_keys = []
        for index, (where, entries) in enumerate(layers):
            later = {name for _w, later_entries in layers[index + 1:] for name, _v, _p in later_entries}
            for name, value, path in entries:
                key = f"{name} ({where})" if (name in later and where) else name
                attrs.add(key, value, path)
                if not where or (parent is tree.root or parent is None):
                    own_keys.append(key)
        shape, dtype = _parse_array_detail(array.detail)
        label = parent_path if (data is array and parent_path) else array.path
        items.append(_DataItem(label or array.name, array, attrs, tuple(own_keys), shape, dtype))
    return items


def _tiff_items(tree: _Tree) -> list[_DataItem]:
    """The recording an OME-TIFF holds: ImSwitch writes its attributes as one
    OME map annotation of flat ``Category:key`` entries (``K`` / ``value``)."""
    if tree.file_format() != "tiff":
        return []
    meta = tree.by_path.get("ome_metadata")
    if meta is None:
        return []
    attrs = Attrs()
    annotations = next((c for c in _descendants(meta, 4) if c.name == "StructuredAnnotations"), None)
    if annotations is None:
        return []
    for node in annotations.children:
        if node.name != "MapAnnotation":
            continue
        maps = node.children
        # one annotation is a dict node, several are a list of them
        for annotation in (maps if maps and all(c.name.startswith("[") for c in maps) else [node]):
            entries = next((c for c in _descendants(annotation, 3) if c.name == "M"), None)
            for entry in (entries.children if entries is not None else ()):
                key = next((c for c in entry.children if c.name == "K"), None)
                value = next((c for c in entry.children if c.name == "value"), None)
                if key is None or not isinstance(key.value, str):
                    continue
                raw = value.value if value is not None else None
                if isinstance(raw, str) and raw.strip()[:1] in ("[", "{"):
                    raw = _structured(raw)          # a list or mapping is JSON text in an OME-TIFF
                attrs.add(key.value, raw, value.path if value is not None else entry.path)
    keys = tuple(attrs.keys())
    if not any(_IMSWITCH_KEY.match(key) for key in keys):
        return []
    series = tree.by_path.get("Series")
    first = series.children[0] if series is not None and series.children else None
    shape, dtype = _parse_array_detail(first.detail) if first is not None else (None, "")
    name = (first.name if first is not None else "") or tree.root.name
    image = _tiff_image(first, meta, shape)
    return [_DataItem(name, first if first is not None else meta, attrs, keys, shape, dtype, image)]


def _tiff_image(series: MetadataNode | None, meta: MetadataNode, shape: tuple[int, ...] | None) -> dict | None:
    """Axis names (the series') and pixel sizes (OME ``Pixels``) of an OME-TIFF."""
    if shape is None:
        return None
    image: dict = {"labels": None, "label_keys": (), "scales": {}}
    axes = next((c for c in (series.children if series is not None else ()) if c.name == "axes"), None)
    labels = _axis_labels_of(axes.value, len(shape)) if axes is not None else None
    if labels is None or "Q" in labels:
        return None
    image["labels"], image["label_keys"] = labels, ("axes",)
    pixels = next((c for c in _descendants(meta, 4) if c.name == "Pixels"), None)
    sizes = {c.name: c.value for c in (pixels.children if pixels is not None else ())}
    for index, label in enumerate(labels):
        if label not in ("X", "Y", "Z"):
            continue
        size = _number(sizes.get(f"PhysicalSize{label}"))
        unit = unit_name(sizes.get(f"PhysicalSize{label}Unit")) or ""
        if size is not None and unit:
            image["scales"][index] = (size, unit, (f"PhysicalSize{label}",))
    return image


def _descendants(node: MetadataNode, depth: int) -> Iterable[MetadataNode]:
    """Nodes below ``node`` down to ``depth`` levels, shallowest first."""
    level = list(node.children)
    for _ in range(depth):
        yield from level
        level = [child for item in level for child in item.children]


def _is_imswitch_item(item: _DataItem) -> bool:
    return any(_IMSWITCH_KEY.match(key) for key in item.own_keys)


# --- reading an ImSwitch recording -----------------------------------------------


@dataclass
class RecordingContext:
    """What the recording reader is given besides the attributes."""

    attrs: Attrs
    label: str = ""
    shape: tuple[int, ...] | None = None
    dtype: str = ""
    detector: str = ""
    file_format: str = ""
    describe_image: bool = True
    #: The decoded ``Participants:json`` block, None for a file without one.
    participants: dict | None = None
    #: Axes and pixel sizes stated outside the attributes (see ``_DataItem.image``).
    image: dict | None = None


class ImSwitchRecordingReader:
    """A recording ImSwitch wrote: flat attributes -> cards and consumed keys."""

    name = "imswitch-recording"

    def section(self, context: RecordingContext, heading: str = "") -> SummarySection:
        attrs = context.attrs
        used: set[str] = set()
        detector = context.detector or _text(attrs.get("recording:detector_name")) or _text(attrs.get("detector_name")) or ""
        context = RecordingContext(**{**context.__dict__, "detector": detector,
                                      "participants": _participants(attrs)})
        attrs.participants = context.participants
        builders: list[tuple[str, Callable[[_Card], None]]] = [
            ("Acquisition", lambda card: self._acquisition(card, context)),
        ]
        if context.describe_image:
            builders.append(("Image", lambda card: _image_from_recording(card, context)))
        builders += [
            ("Took part", lambda card: self._took_part(card, context)),
            ("Scan", lambda card: self._scan(card, context)),
            ("Lasers", self._lasers),
            ("Detectors", lambda card: self._detectors(card, context)),
            ("Stage and positioners", self._positioners),
            ("SLM", _slm_card),
            ("Focus lock", _focus_lock_card),
            ("Setup mode", _setup_mode_card),
            ("Recording", lambda card: self._recording(card, context)),
        ]
        cards = []
        for title, builder in builders:
            card = _build(title, attrs, builder, used)
            if card is not None:
                cards.append(card)
        keys = tuple(attrs.keys())
        other = tuple(sorted(key for key in keys if key not in used))
        other_card = _other_card(attrs, other)
        if other_card is not None:
            cards.append(other_card)
        return SummarySection(
            label=context.label or detector or "recording",
            heading=heading,
            cards=cards,
            keys=keys,
            consumed=frozenset(used & set(keys)),
            other=other,
        )

    # -- Acquisition --
    def _acquisition(self, card: _Card, context: RecordingContext) -> None:
        attrs = context.attrs
        kind = _measurement_kind(attrs, _layout(card, attrs), card.used)
        if kind is not None:
            card.field("Measurement", kind)
        if "acquisition:start_time" in attrs:
            card.field("Recorded", _time_cell(card, "acquisition:start_time"))
        elif "timestamp" in attrs:
            card.field("Recorded", card.value("timestamp", _format_epoch))
        else:
            card.field("Recorded", card.missing("acquisition:start_time"))
        card.field("ImSwitch version", card.value("acquisition:software_version"))
        named = [key for key in ("recording:detector_name", "detector_name") if key in attrs]
        if named:
            texts = {_text(attrs.get(key)) for key in named}
            cell = card.value(named[0])
            card.field("Detector", card.cell(cell.text, named if len(texts) == 1 else named[:1], cell.raw))
        else:
            card.field("Detector", card.cell(context.detector, (), note="Not recorded by name: the data array is named after it.") if context.detector else card.missing("recording:detector_name"))
        if context.shape is not None:
            text = " × ".join(str(n) for n in context.shape)
            card.field("Shape and dtype", card.cell(f"{text}  {context.dtype}".strip(), ()))
        card.field("Outcome", _completion_cell(card))
        card.field_if("Exposure", "acquisition:exposure_time_ms",
                      lambda raw: _with_unit(_number(raw), "ms") if _number(raw) is not None else None)
        card.field_if("Session notes", "notes:session")

    # -- Scan --
    def _scan(self, card: _Card, context: RecordingContext) -> None:
        attrs = context.attrs
        stage = {key.split(":", 1)[1] for key in attrs.keys() if key.startswith("ScanStage:")}
        ttl = {key.split(":", 1)[1] for key in attrs.keys() if key.startswith("ScanTTL:")}
        layout = _layout(card, attrs)
        if not stage and not ttl and layout is None:
            return
        _scan_axes(card, attrs, layout, context)
        if layout is not None and layout.scan_source:
            card.field("Scan panel", card.cell(_SCAN_PANELS.get(layout.scan_source, layout.scan_source),
                                               ("AcquisitionLayout:json",), layout.scan_source))
        stage_time, ttl_time = (_number(attrs.get(key)) if key in attrs else None
                                for key in ("ScanStage:sequence_time", "ScanTTL:sequence_time"))
        same = stage_time is not None and stage_time == ttl_time
        played = _number(attrs.get("ScanStage:dwell_time")) if "ScanStage:dwell_time" in attrs else None
        for key, label in (("ScanStage:sequence_time", "Pixel dwell"),
                           ("ScanTTL:sequence_time", "TTL sequence time"),
                           ("ScanStage:dwell_s", "Dwell"),
                           ("ScanStage:phase_delay", "Phase delay"),
                           ("ScanStage:d3step_delay", "Slice pause")):
            if key not in attrs:
                continue
            cell = _duration_cell(card, key, _TIME_UNITS[key.split(":", 1)[1]])
            if same and key == "ScanTTL:sequence_time":
                continue        # folded into the stage's row
            if key == "ScanStage:sequence_time":
                keys = [*cell.keys] + (["ScanTTL:sequence_time"] if same else [])
                if same:
                    card.used.add("ScanTTL:sequence_time")
                if played is not None and math.isfinite(played):
                    # The dwell that played (whole samples of the scan clock)
                    # beside the one asked for, when they differ.
                    card.used.add("ScanStage:dwell_time")
                    asked = cell.text
                    cell = card.cell(_seconds(played), ["ScanStage:dwell_time", *keys], played,
                                     secondary=f"asked {asked}" if stage_time != played else "",
                                     note="The dwell the scan played; Seconds, as ImSwitch writes it.")
                else:
                    cell = card.cell(cell.text, keys, cell.raw, note=cell.note)
            card.field(label, cell)
        if "ScanTTL:n_linesteps" in attrs:
            card.field("Line steps", card.number("ScanTTL:n_linesteps"))
        if "ScanStage:scan_schedule" in attrs:
            card.field("Timing", card.value("ScanStage:scan_schedule", _schedule_text))
        _ttl_lines(card, attrs)

    # -- Lasers --
    def _lasers(self, card: _Card) -> None:
        lasers = _group_by_device(card.attrs, "Laser")
        if not lasers:
            return
        lasers = _only_participants(card, lasers, "Laser", _participant_names(card.attrs.participants, "lasers"),
                                    gated=_gated_names(card.attrs.participants))
        if not lasers:
            return
        has = lambda attr: any(attr in entries for entries in lasers.values())  # noqa: E731
        columns = ["Laser"]
        specs: list[tuple[str, Callable[[str, dict], SummaryCell]]] = []

        def unit_of(entries):
            return unit_name(_plain(card.attrs.get(entries["Units"]))) if "Units" in entries else ""

        if has("Enabled"):
            specs.append(("On", lambda name, e: card.value(e["Enabled"], _on_off) if "Enabled" in e
                          else card.missing(f"Laser:{name}:Enabled")))
        if has("Value"):
            specs.append(("Live power", lambda name, e: (
                card.value(e["Value"], lambda raw: _power(raw, unit_of(e)))
                if "Value" in e else card.missing(f"Laser:{name}:Value"))
                if "Units" not in e else _with_keys(card, card.value(e["Value"], lambda raw: _power(raw, unit_of(e)))
                                                    if "Value" in e else card.missing(f"Laser:{name}:Value"),
                                                    e["Units"])))
        if has("ScanValue") or has("ScanValueFollowsLive"):
            specs.append(("Scan power", lambda name, e: _scan_power(card, name, e, unit_of(e))))
        if has("ScanPowerControl"):
            specs.append(("Control", lambda name, e: card.value(e["ScanPowerControl"]) if "ScanPowerControl" in e
                          else card.missing(f"Laser:{name}:ScanPowerControl")))
        if has("RangeMin") or has("RangeMax"):
            ranges = [_range(card, name, entries, unit_of(entries)) for name, entries in lasers.items()]
            if len({cell.text for cell in ranges}) == 1 and not ranges[0].missing:
                # The same for every laser: said once, not in a column.
                keys = [key for cell in ranges for key in cell.keys]
                card.field("Power range", card.cell(ranges[0].text, keys, note="The same for every laser."))
            else:
                specs.append(("Range", lambda name, e: _range(card, name, e, unit_of(e))))
        if has("ModulationEnabled") or has("Frequency") or has("DutyCycle"):
            specs.append(("Modulation", lambda name, e: _modulation(card, name, e)))
        if has("Calibration"):
            specs.append(("Calibration", lambda name, e: card.value(e["Calibration"], _calibration)
                          if "Calibration" in e else card.missing(f"Laser:{name}:Calibration")))
        table = SummaryTable(columns + [title for title, _ in specs])
        for name, entries in lasers.items():
            nm, note = laser_wavelength(name, card.attrs.get(entries["Wavelength"]) if "Wavelength" in entries else None)
            row = [card.cell(name, (entries["Wavelength"],) if "Wavelength" in entries else (),
                             wavelength_nm=nm, note=note)]
            for _title, make in specs:
                row.append(make(name, entries))
            table.rows.append(row)
        # Anything else a laser records (a key this card has no column for)
        # stays unused and is listed under Other.
        card.card.tables.append(table)

    # -- Detectors --
    def _detectors(self, card: _Card, context: RecordingContext) -> None:
        detectors = _group_by_device(card.attrs, "Detector")
        if not detectors:
            return
        block = context.participants
        detectors = _only_participants(card, detectors, "Detector",
                                       {block["detector"]} if block and block.get("detector") else None,
                                       keep_all_if_none_match=True)
        params = {name: {attr[len("Param:"):]: key for attr, key in entries.items() if attr.startswith("Param:")}
                  for name, entries in detectors.items()}
        has = lambda attr: any(attr in entries for entries in detectors.values())  # noqa: E731
        columns = ["Detector"]
        specs = []
        if has("Model"):
            specs.append(("Model", lambda name, e, p: card.value(e["Model"]) if "Model" in e
                          else card.missing(f"Detector:{name}:Model")))
        if has("Pixel size"):
            specs.append(("Pixel size", lambda name, e, p: _detector_pixel_size(card, name, e, p)))
        if any(_exposure_params(p) for p in params.values()):
            specs.append(("Exposure", lambda name, e, p: _joined(card, [(label, p[label]) for label in _exposure_params(p)],
                                                                 f"Detector:{name}:Param:Exposure")))
        if has("Binning"):
            specs.append(("Binning", lambda name, e, p: card.value(e["Binning"]) if "Binning" in e
                          else card.missing(f"Detector:{name}:Binning")))
        if has("ROI"):
            specs.append(("ROI", lambda name, e, p: _roi_cell(card, e["ROI"]) if "ROI" in e
                          else card.missing(f"Detector:{name}:ROI")))
        shown = {"Camera pixel size source"}
        if any(set(p) - shown - set(_exposure_params(p)) for p in params.values()):
            specs.append(("Other parameters", lambda name, e, p: _joined(
                card, [(label, key) for label, key in p.items()
                       if label not in shown and label not in _exposure_params(p)], "", empty="none")))
        table = SummaryTable(columns + [title for title, _ in specs])
        for name, entries in detectors.items():
            row = [card.cell(name, ())]
            for _title, make in specs:
                row.append(make(name, entries, params[name]))
            table.rows.append(row)
        card.card.tables.append(table)

    # -- Stage and positioners --
    def _positioners(self, card: _Card) -> None:
        positioners: dict[str, list[tuple[str, str, str]]] = {}
        for key in card.attrs.keys():
            parts = key.split(":")
            if parts[0] != "Positioner" or len(parts) < 4:
                continue
            name, axis, attr = ":".join(parts[1:-2]), parts[-2], parts[-1]
            positioners.setdefault(name, []).append((axis, attr, key))
        if not positioners:
            return
        table = SummaryTable(["Positioner", "Position"])
        for name, entries in sorted(positioners.items()):
            for axis, attr, key in sorted(entries, key=lambda entry: (entry[1] != "Position", entry[0], entry[1])):
                label = name if axis == name else f"{name} {axis}"
                if attr != "Position":
                    label += f" ({_humanize(attr).lower()})"
                table.rows.append([card.cell(label, ()), _bare(card, card.number(key))])
        card.card.tables.append(table)

    # -- Recording --
    def _recording(self, card: _Card, context: RecordingContext) -> None:
        attrs = context.attrs
        card.field_if("Mode", "Rec:Mode")
        if "rec_mode" in attrs:
            card.field("Written as", card.value("rec_mode"))
        planned = _int(attrs.get("recording:planned_frames"))
        actual_key = "recording:actual_frames" if "recording:actual_frames" in attrs else "recording:frames_committed"
        actual = _int(attrs.get(actual_key))
        if planned is not None or actual is not None:
            keys = [key for key in ("recording:planned_frames", actual_key) if key in attrs]
            text = f"{_count(planned)} planned, {_count(actual)} written"
            card.field("Frames", card.cell(text, keys, {key: attrs.get(key) for key in keys}))
            for key in ("recording:expected_frames", "recording:frames_per_stack", "recording:frames_committed"):
                if key in attrs and _int(attrs.get(key)) in (planned if key != "recording:frames_committed" else actual,):
                    card.used.add(key)     # says the same as the row above
        else:
            card.field("Frames", card.missing("recording:planned_frames", "recording:actual_frames"))
        if "recording:planned_partitions" in attrs or "recording:actual_partitions" in attrs:
            keys = [key for key in ("recording:planned_partitions", "recording:actual_partitions") if key in attrs]
            card.field("Partitions", card.cell(
                f"{_count(_int(attrs.get('recording:actual_partitions')))} of "
                f"{_count(_int(attrs.get('recording:planned_partitions')))}", keys))
        card.field_if("Discarded frames", "recording:discarded_frames")
        if "recording:num_timepoints" in attrs or "recording:lapse_index" in attrs:
            keys = [key for key in ("recording:lapse_index", "recording:num_timepoints") if key in attrs]
            index = _int(attrs.get("recording:lapse_index"))
            total = _int(attrs.get("recording:num_timepoints"))
            text = f"timepoint {index + 1 if index is not None else '?'} of {_count(total)}"
            card.field("Time lapse", card.cell(text, keys))
        card.field_if("Lapse interval", "recording:lapse_interval_s",
                      lambda raw: _with_unit(_number(raw), "s") if _number(raw) is not None else None)
        if "recording:planned_start_time" in attrs:
            card.field("Planned start", _time_cell(card, "recording:planned_start_time"))
        card.field_if("One file for all timepoints", "recording:single_lapse_file", _yes_no)
        if "recording:source_format" in attrs:
            card.field("File format", card.value("recording:source_format"))
        elif context.file_format:
            card.field("File format", card.cell(context.file_format.upper(), ()))
        card.field_if("Dataset", "recording:dataset_path")
        if "writing" in attrs:
            card.field("Writing", card.value("writing", lambda raw: (
                "still being written" if _bool(raw) else "finished") if _bool(raw) is not None else None))
        for key in sorted(attrs.keys()):
            if key in card.used:
                continue
            if key.startswith("Rec:"):
                card.field(f"{_humanize(key[4:])} (Recording panel)", card.value(key, _null_text))
            elif key.startswith("recording:") and key not in ("recording:completion_outcome",
                                                              "recording:detector_name"):
                card.field(_humanize(key[len("recording:"):]), card.value(key))


# --- card helpers ---------------------------------------------------------------


def _format_time(raw: Any) -> str | None:
    """An ISO date-time, compact: ``2026-11-30 14:22 UTC`` (seconds and the
    full value are in the tooltip, see :func:`_time_cell`)."""
    text = _text(raw)
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    offset = moment.utcoffset()
    if offset is None:
        zone = ""
    elif not offset:
        zone = " UTC"
    else:
        minutes = int(offset.total_seconds() // 60)
        sign = "+" if minutes >= 0 else "−"
        hours, rest = divmod(abs(minutes), 60)
        zone = f" UTC{sign}{hours}" + (f":{rest:02d}" if rest else "")
    return moment.strftime("%Y-%m-%d %H:%M") + zone


def _time_cell(card: "_Card", key: str) -> SummaryCell:
    cell = card.value(key, _format_time)
    if cell.missing:
        return cell
    return card.cell(cell.text, cell.keys, cell.raw, note=f"Recorded as {raw_text(cell.raw)}")


def _format_epoch(raw: Any) -> str | None:
    number = _number(raw)
    if number is None or not math.isfinite(number):
        return None
    try:
        return datetime.fromtimestamp(number, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        return None


def _on_off(raw: Any) -> str | None:
    flag = _bool(raw)
    return None if flag is None else ("on" if flag else "off")


def _yes_no(raw: Any) -> str | None:
    flag = _bool(raw)
    return None if flag is None else ("yes" if flag else "no")


def _null_text(raw: Any) -> str | None:
    text = _text(raw)
    return "not set" if text in ("null", "None", "") else None


def _count(value: int | None) -> str:
    return "?" if value is None else str(value)


def _completion_cell(card: _Card) -> SummaryCell:
    attrs = card.attrs
    outcome_key = "recording:completion_outcome"
    outcome = (_text(attrs.get(outcome_key)) or "").strip() if outcome_key in attrs else ""
    planned = _int(attrs.get("recording:planned_frames"))
    actual_key = "recording:actual_frames" if "recording:actual_frames" in attrs else "recording:frames_committed"
    actual = _int(attrs.get(actual_key))
    keys = [key for key in (outcome_key, "recording:planned_frames", actual_key) if key in attrs]
    status = ""
    if outcome == "complete":
        text = f"complete ({actual} of {planned} frames)" if None not in (actual, planned) else "complete"
        status = "ok"
    elif outcome == "stopped_early":
        status = "warn"
        if actual is not None:
            text = f"stopped early after {actual}" + (f" of {planned}" if planned is not None else "") + " frames"
        else:
            text = "stopped early"
    elif outcome:
        text = outcome
    elif _bool(attrs.get("writing")) is True:
        return card.cell("still being written", ("writing",))
    else:
        return card.missing(outcome_key)
    return card.cell(text, keys, {key: attrs.get(key) for key in keys}, status=status)


def _power(raw: Any, unit: str) -> str | None:
    number = _number(raw)
    return None if number is None else _with_unit(number, unit)


_BARE_NOTE = "No unit is recorded for this value, and the file format does not fix one."


def _bare(card: _Card, cell: SummaryCell) -> SummaryCell:
    """``cell`` (a number shown without a unit) saying why in its tooltip."""
    if cell.missing or _number(cell.raw) is None:
        return cell
    return card.cell(cell.text, cell.keys, cell.raw, status=cell.status, note=_BARE_NOTE)


def _with_keys(card: _Card, cell: SummaryCell, *extra: str) -> SummaryCell:
    """``cell`` also naming (and using) ``extra`` keys, e.g. the unit's."""
    if cell.missing:
        return cell
    keys = tuple(dict.fromkeys((*cell.keys, *extra)))
    return card.cell(cell.text, keys, cell.raw)


def _scan_power(card: _Card, name: str, entries: dict, unit: str) -> SummaryCell:
    follows_key = entries.get("ScanValueFollowsLive")
    follows = _bool(card.attrs.get(follows_key)) if follows_key else None
    value_key = entries.get("ScanValue")
    if value_key is None:
        if follows:
            return card.cell("same as Live", (follows_key,))
        return card.missing(f"Laser:{name}:ScanValue")
    cell = card.value(value_key, lambda raw: _power(raw, unit))
    keys = [value_key] + ([entries["Units"]] if "Units" in entries else [])
    if follows_key:
        keys.append(follows_key)
    return card.cell(cell.text, keys, card.attrs.get(value_key), secondary="follows Live" if follows else "",
                     note="Scan power follows the Live power." if follows else "")


def _range(card: _Card, name: str, entries: dict, unit: str) -> SummaryCell:
    low_key, high_key = entries.get("RangeMin"), entries.get("RangeMax")
    if not low_key or not high_key:
        return card.missing(f"Laser:{name}:RangeMin", f"Laser:{name}:RangeMax")
    low, high = _number(card.attrs.get(low_key)), _number(card.attrs.get(high_key))
    keys = [low_key, high_key] + ([entries["Units"]] if "Units" in entries else [])
    if low is None or high is None:
        text = f"{raw_text(card.attrs.get(low_key))} – {raw_text(card.attrs.get(high_key))}"
    else:
        text = f"{format_number(low)} – {_with_unit(high, unit)}"
    return card.cell(text, keys)


def _modulation(card: _Card, name: str, entries: dict) -> SummaryCell:
    keys = [entries[attr] for attr in ("ModulationEnabled", "Frequency", "DutyCycle") if attr in entries]
    if not keys:
        return card.missing(f"Laser:{name}:ModulationEnabled")
    enabled = _bool(card.attrs.get(entries["ModulationEnabled"])) if "ModulationEnabled" in entries else None
    parts = []
    if "ModulationEnabled" in entries:
        parts.append("on" if enabled else ("off" if enabled is False else raw_text(card.attrs.get(entries["ModulationEnabled"]))))
    for attr, label in (("Frequency", "frequency"), ("DutyCycle", "duty cycle")):
        if attr in entries:
            number = _number(card.attrs.get(entries[attr]))
            parts.append(f"{label} {format_number(number) if number is not None else raw_text(card.attrs.get(entries[attr]))}")
    return card.cell(", ".join(parts), keys)


def _calibration(raw: Any) -> str | None:
    value = _plain(raw)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if value is None:
        return "none (raw units)"
    if isinstance(value, Mapping):
        ident = value.get("id")
        return str(ident) if ident else None
    return None


def _group_by_device(attrs: Attrs, category: str) -> dict[str, dict[str, str]]:
    """``Category:<name>:<attr>`` keys -> ``{name: {attr: key}}``, in key order.

    Device names may contain spaces and brackets (``488 (EXC)``); the last
    component is the attribute, except ``Param:<Name>`` under a detector.
    """
    devices: dict[str, dict[str, str]] = {}
    for key in attrs.keys():
        parts = key.split(":")
        if parts[0] != category or len(parts) < 3:
            continue
        if category == "Detector" and "Param" in parts[2:-1]:
            at = parts.index("Param", 2)
            name, attr = ":".join(parts[1:at]), "Param:" + ":".join(parts[at + 1:])
        else:
            name, attr = ":".join(parts[1:-1]), parts[-1]
        devices.setdefault(name, {})[attr] = key
    return dict(sorted(devices.items()))


def _exposure_params(params: Mapping[str, str]) -> list[str]:
    return [label for label in params if "exposure" in label.lower()]


def _joined(card: _Card, entries: list[tuple[str, str]], missing_key: str, *, empty: str = "") -> SummaryCell:
    if not entries:
        return card.cell(empty, ()) if empty else card.missing(missing_key)
    parts, keys = [], []
    for label, key in entries:
        value = card.attrs.get(key)
        number = _number(value)
        parts.append(f"{label} {format_number(number) if number is not None and not isinstance(_plain(value), str) else raw_text(value)}")
        keys.append(key)
    return card.cell("; ".join(parts), keys, {key: card.attrs.get(key) for key in keys})


def _roi(raw: Any) -> str | None:
    numbers = _numbers(raw)
    if not numbers or len(numbers) != 4:
        return None
    x0, y0, width, height = (format_number(n) for n in numbers)
    return f"{x0}, {y0} · {width} × {height}"


def _roi_cell(card: _Card, key: str) -> SummaryCell:
    cell = card.value(key, _roi)
    if cell.text == raw_text(cell.raw):
        return cell
    return card.cell(cell.text, cell.keys, cell.raw,
                     note="x0, y0 · width × height, in camera pixels (the frame's top-left corner and size).")


def _detector_pixel_size(card: _Card, name: str, entries: dict, params: dict) -> SummaryCell:
    """``Detector:<name>:Pixel size`` is ``DetectorManager.pixelSizeUm``:
    ``[z, y, x]`` in µm, z set to 1 when not scanned. Shown ``y × x`` (one
    number when square), z only when it is not the placeholder 1."""
    if "Pixel size" not in entries:
        return card.missing(f"Detector:{name}:Pixel size")
    key = entries["Pixel size"]
    numbers = _numbers(card.attrs.get(key))
    note = ""
    if numbers and len(numbers) == 3 and all(math.isfinite(n) for n in numbers):
        z, y, x = numbers
        text = _with_unit(y, "µm") if y == x else f"{format_number(y)} × {_with_unit(x, 'µm')}"
        if z != 1:
            text += f", z {_with_unit(z, 'µm')}"
        note = "Recorded as [z, y, x] in µm (z is 1 when not scanned); shown as y × x."
    elif numbers and len(numbers) == 1 and math.isfinite(numbers[0]):
        text = _with_unit(numbers[0], "µm")
    else:
        text = raw_text(card.attrs.get(key))
    keys = [key]
    source_key = params.get("Camera pixel size source")
    status, secondary = "", ""
    if source_key:
        source = _pixel_size_source(card.attrs.get(source_key))
        if source:
            secondary = source
            status = "warn" if source == "assumed" else ""
        keys.append(source_key)
    return card.cell(text, keys, card.attrs.get(key), status=status, secondary=secondary, note=note)


def _pixel_size_source(raw: Any) -> str:
    """What ``Camera pixel size source`` says (``DetectorManager``)."""
    text = (_text(raw) or "").strip()
    return {"assumed default": "assumed", "setup file": "from setup file", "user": "set by user"}.get(text, text)


def _layout(card: _Card, attrs: Attrs):
    """The acquisition layout recorded with the frames, or None."""
    if "AcquisitionLayout:json" not in attrs:
        return None
    from imswitch.imcommon.model.acquisition_layout import decode_acquisition_layout

    raw = _plain(attrs.get("AcquisitionLayout:json"))
    try:
        layout = decode_acquisition_layout(raw if isinstance(raw, (str, bytes)) else json.dumps(raw))
    except Exception:
        return None
    card.used.update(key for key in ("AcquisitionLayout:json", "AcquisitionLayout:schema") if key in attrs)
    return layout


_SCAN_KINDS = ("scan_x", "scan_y", "scan_z")


def _scan_axes(card: _Card, attrs: Attrs, layout, context: RecordingContext) -> None:
    """One row per scanned axis: role, device, length, step, centre, pixels."""
    lengths = _numbers(attrs.get("ScanStage:axis_length")) or []
    steps = _numbers(attrs.get("ScanStage:axis_step_size")) or []
    centres = _numbers(attrs.get("ScanStage:axis_centerpos")) or []
    starts = _numbers(attrs.get("ScanStage:axis_startpos")) or []
    directions = _plain(attrs.get("ScanStage:positive_direction"))
    directions = list(directions.tolist() if isinstance(directions, np.ndarray) else directions or []) \
        if isinstance(directions, (list, tuple, np.ndarray)) else []
    dim_devices = _texts(attrs.get("ScanStage:scan_dim_target_device")) or []
    devices = _texts(attrs.get("ScanStage:target_device")) or []
    physical = dict(zip(_texts(attrs.get("ScanStage:scan_axis_devices")) or [],
                        _texts(attrs.get("ScanStage:scan_axis_physical")) or []))
    unit_key = "ScanStage:axis_step_size_unit"
    units = _texts(attrs.get(unit_key)) if unit_key in attrs else None
    count = max(len(lengths), len(steps), len(dim_devices))

    loops = [loop for loop in (layout.event_loops if layout is not None else ()) if loop.kind in _SCAN_KINDS]
    # Outermost first: the innermost loop is the fast axis.
    roles = {}
    for rank, loop in enumerate(reversed(loops)):
        roles[loop.kind] = ("fast", "slow")[rank] if rank < 2 else "outer"

    def device_of(index):
        if dim_devices:
            name = dim_devices[index] if index < len(dim_devices) else None
            return None if name in (None, "None", "") else name
        return devices[index] if index < len(devices) else None

    def kind_of(device, index):
        letter = (physical.get(device) or "").lower()
        if letter in "xyz" and letter:
            return f"scan_{letter}"
        name = (device or "").lower()
        for letter in "xyz":
            if letter in name:
                return f"scan_{letter}"
        return _SCAN_KINDS[min(index, 2)]

    rows = []
    for index in range(count):
        device = device_of(index)
        length = lengths[index] if index < len(lengths) else None
        step = steps[index] if index < len(steps) else None
        if dim_devices and device is None:
            continue    # a dimension the scan did not drive
        if not dim_devices and (length is None or step in (None, 0) or round(abs(length / step)) <= 1):
            continue
        kind = kind_of(device, index)
        loop = next((item for item in loops if item.kind == kind), None)
        unit = unit_name(units[index] if units and index < len(units) else (units[0] if units else "")) if units else \
            (unit_name(loop.unit) if loop is not None and loop.unit else "")
        unit_keys = [unit_key] if units else (["AcquisitionLayout:json"] if loop is not None and loop.unit else [])
        role = roles.get(kind)
        device_keys = [key for key in ("ScanStage:scan_dim_target_device", "ScanStage:target_device")
                       if key in attrs][:1]
        # The direction only when it is not the usual one, as a qualifier.
        flag = _bool(directions[index]) if index < len(directions) else None
        if index < len(directions):
            device_keys.append("ScanStage:positive_direction")
        row = [card.cell(role, ("AcquisitionLayout:json",)) if role else card.missing("AcquisitionLayout:json"),
               card.cell(device or kind[-1].upper(), device_keys,
                         secondary="reversed" if flag is False else "",
                         note="Scanned in the negative direction." if flag is False else "")]
        for values, key in ((lengths, "ScanStage:axis_length"), (steps, "ScanStage:axis_step_size"),
                            (centres, "ScanStage:axis_centerpos")):
            if index < len(values):
                row.append(card.cell(_with_unit(values[index], unit), [key, *unit_keys], values[index]))
            else:
                row.append(card.missing(key) if key not in attrs else card.cell(raw_text(attrs.get(key)), (key,)))
        pixels = None
        pixel_keys: list[str] = []
        if loop is not None:
            pixels, pixel_keys = loop.count, ["AcquisitionLayout:json"]
        elif index == 0 and _int(attrs.get("ScanTTL:Nx")) is not None:
            pixels, pixel_keys = _int(attrs.get("ScanTTL:Nx")), ["ScanTTL:Nx"]
        elif index == 1 and _int(attrs.get("ScanTTL:Ny")) is not None:
            pixels, pixel_keys = _int(attrs.get("ScanTTL:Ny")), ["ScanTTL:Ny"]
        row.append(card.cell(str(pixels), pixel_keys) if pixels is not None else card.missing("AcquisitionLayout:json"))
        rows.append(row)
    # Nx/Ny restate the pixel counts; the start positions are the centre's
    # offsets in another convention. Both are in the raw tree.
    raster = {}
    for row in rows:
        role, length, pixels = row[0].text, row[2].raw, _int(row[5].text)
        if role in ("fast", "slow") and isinstance(length, float) and length > 0 and pixels:
            raster[role] = (row[1].text, length, pixels)
            raster["unit"] = row[2].text[len(format_number(length)):].strip()
    if "fast" in raster and "slow" in raster:
        card.card.raster = raster
    if rows:
        for key in ("ScanTTL:Nx", "ScanTTL:Ny", "ScanStage:axis_startpos", "ScanStage:scan_axis_devices",
                    "ScanStage:scan_axis_physical", "ScanStage:target_device"):
            if key in attrs and (key != "ScanStage:axis_startpos" or starts):
                card.used.add(key)
        card.card.tables.append(SummaryTable(["Role", "Device", "Length", "Step", "Centre", "Pixels"], rows))
    elif loops:
        table = SummaryTable(["Role", "Axis", "Step", "Pixels"])
        for loop in reversed(loops):
            unit = unit_name(loop.unit) if loop.unit else ""
            table.rows.append([card.cell(roles.get(loop.kind, ""), ("AcquisitionLayout:json",)),
                               card.cell(loop.kind[-1].upper(), ("AcquisitionLayout:json",)),
                               card.cell(_with_unit(loop.step, unit), ("AcquisitionLayout:json",))
                               if loop.step is not None else card.missing("AcquisitionLayout:json"),
                               card.cell(str(loop.count), ("AcquisitionLayout:json",))])
        card.card.tables.append(table)


#: The unit each scan timing key is written in. Not in the file: fixed by the
#: code that writes it -- every ImSwitch scan panel and signal designer takes
#: ``sequence_time`` (the pixel dwell) in seconds and ``phase_delay`` (the
#: galvo's lag) in microseconds (``scan_parameters.lag_samples_for``).
_TIME_UNITS = {"sequence_time": 1.0, "dwell_s": 1.0, "dwell_time": 1.0, "phase_delay": 1e-6, "d3step_delay": 1e-6}
_TIME_UNIT_NOTES = {
    1.0: "Seconds: ImSwitch's scan panels write this key in seconds (no unit is stored in the file).",
    1e-6: "Microseconds: ImSwitch's scan panels write this key in µs (no unit is stored in the file).",
}


def _duration_cell(card: "_Card", key: str, factor: float) -> SummaryCell:
    """A time written in a fixed unit, shown in a readable one (``20 µs``)."""
    if key not in card.attrs:
        return card.missing(key)
    raw = card.attrs.get(key)
    number = _number(raw)
    if number is None or not math.isfinite(number):
        return card.cell(raw_text(raw), (key,), raw)
    note = _TIME_UNIT_NOTES[factor] if not key.endswith("_s") else ""
    return card.cell(_seconds(number * factor), (key,), raw, note=note)


def _schedule_text(raw: Any) -> str | None:
    value = _plain(raw)
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, Mapping):
        return None
    parts = []
    policy = value.get("policy")
    ident = policy.get("id") if isinstance(policy, Mapping) else None
    if ident:
        parts.append(f"policy {ident}")
    grid = _number(value.get("grid_s"))
    if grid is not None:
        parts.append(f"grid {_seconds(grid)}")
    changes = value.get("changes")
    if isinstance(changes, list) and changes:
        parts.append(f"{len(changes)} rounding change(s)")
    return ", ".join(parts) or None


def _ttl_lines(card: _Card, attrs: Attrs) -> None:
    """The lines the scan switched, when ``ScanTTL:*`` says it compactly."""
    key = "ScanTTL:target_device"
    targets = _texts(attrs.get(key)) if key in attrs else None
    if not targets:
        return
    columns = ["TTL line"]
    per_device = []
    for column, name in (("Line steps on", "ScanTTL:linestep_enable"),
                         ("Line step power", "ScanTTL:linestep_power_percent"),
                         ("Start", "ScanTTL:TTL_start"), ("End", "ScanTTL:TTL_end")):
        value = _plain(attrs.get(name)) if name in attrs else None
        if isinstance(value, Mapping) and all(device in value for device in targets):
            per_device.append((column, name, lambda device, v=value: v[device]))
        elif isinstance(value, (list, tuple, np.ndarray)) and len(value) == len(targets) and not isinstance(value, str):
            seq = list(value.tolist() if isinstance(value, np.ndarray) else value)
            per_device.append((column, name, lambda device, s=seq: s[targets.index(device)]))
    table = SummaryTable(columns + [column for column, _n, _g in per_device])
    for device in targets:
        row = [card.cell(device, (key,))]
        for column, name, getter in per_device:
            item = getter(device)
            if column == "Line steps on":
                flags = [_bool(flag) for flag in (item if isinstance(item, list) else [item])]
                text = ", ".join("on" if flag else ("off" if flag is False else "?") for flag in flags)
            elif column == "Line step power":
                numbers = _numbers(item if isinstance(item, list) else [item])
                text = ", ".join(_with_unit(n, "%") for n in numbers) if numbers else raw_text(item)
            else:
                numbers = _numbers(item if isinstance(item, list) else [item])
                text = ", ".join(format_number(n) for n in numbers) if numbers else raw_text(item)
            row.append(card.cell(text, (name,), item))
        table.rows.append(row)
    card.card.tables.append(table)


# --- lasers' colours -------------------------------------------------------------

#: A laser named by its wavelength alone: "488", "640nm", "488 (EXC)", "405 nm (ON)".
_WAVELENGTH_NAME = re.compile(r"^\s*(\d{3,4})\s*(?:nm)?\s*(?:\([^()]*\))?\s*$", re.IGNORECASE)
#: Or naming it with its unit somewhere: "Cobolt 488 nm", "laser-640nm".
_WAVELENGTH_TOKEN = re.compile(r"(?<![\d.])(\d{3,4})\s*nm(?![a-z])", re.IGNORECASE)
_WAVELENGTH_RANGE = (200.0, 2500.0)


def laser_wavelength(name: str, recorded: Any = None) -> tuple[float | None, str]:
    """``(wavelength in nm, where it came from)`` for a laser, or ``(None, "")``.

    A recorded wavelength wins. Otherwise the name is read only when it is
    unambiguous: the name *is* a wavelength (``488``, ``640nm``, ``488 (EXC)``)
    or carries exactly one number followed by ``nm`` (``Cobolt 488 nm``).
    ``Laser 2``, ``405on``, ``MPB 2W`` or two ``nm`` numbers give nothing.
    """
    number = _number(recorded) if recorded is not None else None
    if number is not None and _WAVELENGTH_RANGE[0] <= number <= _WAVELENGTH_RANGE[1]:
        return number, "Wavelength as recorded."
    text = str(name or "")
    match = _WAVELENGTH_NAME.match(text)
    candidates = [match.group(1)] if match else _WAVELENGTH_TOKEN.findall(text)
    if len(candidates) != 1:
        return None, ""
    value = float(candidates[0])
    if not (_WAVELENGTH_RANGE[0] <= value <= _WAVELENGTH_RANGE[1]):
        return None, ""
    return value, f"Wavelength {format_number(value)} nm read from the laser's name, not recorded."


# --- what kind of measurement ---------------------------------------------------


def _measurement_kind(attrs: Attrs, layout, used: set) -> SummaryCell | None:
    """What kind of measurement, from recorded facts only; None when it
    cannot be told."""
    loops = list(layout.event_loops) if layout is not None else []
    kinds = {loop.kind for loop in loops}
    partitions = list(layout.partitions) if layout is not None else []
    lapse_total = _int(attrs.get("recording:num_timepoints"))
    lapse_index = _int(attrs.get("recording:lapse_index"))
    parts, keys = [], []
    if "tcspc_bin" in kinds:
        parts.append("Time-resolved (TCSPC)")
        keys.append("AcquisitionLayout:json")
    if "tile" in kinds or any(getattr(p, "kind", "") == "tile" for p in partitions):
        parts.append("Tiling")
        keys.append("AcquisitionLayout:json")
    scanned = kinds & set(_SCAN_KINDS) or {key for key in attrs.keys() if key.startswith("ScanStage:axis_length")}
    if scanned:
        panel = _SCAN_PANELS.get(getattr(layout, "scan_source", None) or "", getattr(layout, "scan_source", None))
        parts.append(panel or "Stage scan")
        keys.append("AcquisitionLayout:json" if layout is not None else "ScanStage:axis_length")
    if lapse_total is not None and lapse_total > 1:
        text = "time lapse" if parts else "Time lapse"
        if lapse_index is not None:
            text += f" (timepoint {lapse_index + 1} of {lapse_total})"
        parts.append(text)
        keys += ["recording:num_timepoints", "recording:lapse_index"]
    if not parts:
        mode = (_text(attrs.get("rec_mode")) or "").lower()
        rec_mode = (_text(attrs.get("Rec:Mode")) or "")
        if mode == "snap" or rec_mode.lower() == "snap":
            parts.append("Snapshot")
            keys += ["rec_mode", "Rec:Mode"]
        elif mode == "recording" or rec_mode:
            parts.append("Recording")
            keys += ["rec_mode", "Rec:Mode"]
    if not parts:
        return None
    return _attrs_cell(attrs, " · ".join(parts), [key for key in dict.fromkeys(keys) if key in attrs] or keys[:1],
                       used=used)


def _seconds(value: float) -> str:
    """A duration in seconds in the unit that reads best: ``20 µs``, ``1 ms``."""
    if value == 0:
        return "0 s"
    for factor, unit in ((1.0, "s"), (1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns")):
        if abs(value) >= factor * 0.9995 or unit == "ns":
            return _with_unit(float(f"{value / factor:.4g}"), unit)
    return _with_unit(value, "s")


# --- Image ----------------------------------------------------------------------


def _axis_labels_of(value: Any, ndim: int) -> list[str] | None:
    value = _plain(value)
    if isinstance(value, str):
        labels = [part.strip() for part in value.split(",")] if "," in value else list(value.strip())
    else:
        labels = _texts(value)
    if not labels or len(labels) != ndim:
        return None
    return [label.upper() if len(label) == 1 else label for label in labels]


def _time_axis_cells(card: _Card, size: int) -> list[SummaryCell]:
    """Pixel size and extent of a T axis. The file records no interval for a
    scan's frame axis (``time_interval_known`` false) and the T of a single
    scan volume is only the writer's one-frame wrapper; neither is shown as a
    duration."""
    key = "time_interval_known"
    keys = (key,) if key in card.attrs else ()
    known = _bool(card.attrs.get(key)) if keys else None
    if size == 1:
        note = "One frame: the volume is stored with a leading one-frame axis. No time between frames is recorded."
        cell = card.cell("one frame", keys, note=note)
    elif known is False:
        cell = card.cell("no interval", keys, note="The file records no time between frames.")
    else:
        cell = card.cell("—", keys)
    return [cell, card.cell("—", ())]


def _image_table(card: _Card, *, shape: Sequence[int] | None, dtype: str, labels: Sequence[str] | None,
                 label_keys: Sequence[str], scales: dict[int, tuple[float, str, tuple[str, ...]]],
                 scale_missing_keys: Sequence[str], note: str = "", note_keys: Sequence[str] = (),
                 show_shape: bool = True) -> None:
    """Axes, pixel size and extent; ``scales`` maps an axis index to
    ``(size, unit, keys)``."""
    if shape is not None and show_shape:
        card.field("Shape and dtype", card.cell(f"{' × '.join(str(n) for n in shape)}  {dtype}".strip(), ()))
    if shape is None:
        if labels:
            card.field("Axes", card.cell(" ".join(labels), label_keys))
        return
    if not labels and label_keys:
        card.field("Axes", card.missing(*label_keys))
    table = SummaryTable(["Axis", "Pixels", "Pixel size", "Extent"])
    for index, size in enumerate(shape):
        name = labels[index] if labels and index < len(labels) else f"axis {index}"
        row = [card.cell(name, label_keys), card.cell(str(size), ())]
        if index in scales:
            scale, unit, keys = scales[index]
            text = _with_unit(scale, unit)
            status, secondary = "", ""
            if note and name in ("Y", "X"):
                secondary = note
                keys = (*keys, *note_keys)
                status = "warn" if note == "assumed" else ""
            row.append(card.cell(text, keys, scale, status=status, secondary=secondary))
            row.append(card.cell(_with_unit(scale * size, unit), keys, scale * size))
        elif name.lower() in ("t", "time"):
            row.extend(_time_axis_cells(card, size))
        elif name in ("T", "C") or name.lower() in ("t", "c", "time", "channel"):
            row.append(card.cell("—", ()))
            row.append(card.cell("—", ()))
        else:
            row.append(card.missing(*scale_missing_keys))
            row.append(card.missing(*scale_missing_keys))
        table.rows.append(row)
    if table.rows:
        card.card.tables.append(table)
    field_of_view = [(labels[i] if labels else "", shape[i], scales[i]) for i in range(len(shape))
                     if i in scales and labels and labels[i] in ("Y", "X")]
    if len(field_of_view) == 2 and field_of_view[0][2][1] == field_of_view[1][2][1]:
        unit = field_of_view[0][2][1]
        (_, ny, (sy, _, ky)), (_, nx, (sx, _, kx)) = field_of_view
        card.field("Field of view", card.cell(
            f"{format_number(sx * nx)} × {_with_unit(sy * ny, unit)} (x × y)", (*kx, *ky)))


def _element_size_scales(card: _Card, key: str, labels: Sequence[str] | None, ndim: int) -> dict:
    """``element_size_um`` (``[z, y, x]`` µm, as the file format documents it)."""
    numbers = _numbers(card.attrs.get(key))
    if not numbers:
        return {}
    scales = {}
    if len(numbers) == 3 and labels and "Y" in labels and "X" in labels:
        for name, size in zip(("Z", "Y", "X"), numbers):
            if name in labels:
                scales[labels.index(name)] = (size, "µm", (key,))
    elif len(numbers) <= ndim:
        offset = ndim - len(numbers)
        for index, size in enumerate(numbers):
            if labels and labels[offset + index] in ("T", "C"):
                continue
            scales[offset + index] = (size, "µm", (key,))
    return scales


def _image_from_recording(card: _Card, context: RecordingContext) -> None:
    attrs = context.attrs
    shape = context.shape
    ndim = len(shape) if shape is not None else 0
    labels = _axis_labels_of(attrs.get("axes"), ndim) if "axes" in attrs and shape is not None else None
    if labels is not None:
        card.used.add("axes")
    scales = _element_size_scales(card, "element_size_um", labels, ndim) if "element_size_um" in attrs else {}
    if scales:
        card.used.add("element_size_um")
    label_keys = ("axes",) if "axes" in attrs else ()
    if context.image and labels is None and not scales:
        labels, label_keys = context.image["labels"], context.image["label_keys"]
        scales = dict(context.image["scales"])
    note, note_keys = "", ()
    source_key = f"Detector:{context.detector}:Param:Camera pixel size source"
    if context.detector and source_key in attrs:
        note, note_keys = _pixel_size_source(attrs.get(source_key)), (source_key,)
        card.used.add(source_key)
    _image_table(card, shape=shape, dtype=context.dtype, labels=labels,
                 label_keys=label_keys,
                 scales=scales, scale_missing_keys=("element_size_um",), note=note, note_keys=note_keys,
                 show_shape=False)


# --- Other ----------------------------------------------------------------------


def _other_card(attrs: Attrs, keys: Sequence[str], title: str = "Other") -> SummaryCard | None:
    if not keys:
        return None
    card = _Card(title, attrs)
    table = SummaryTable(["Name", "Value"])
    for key in keys:
        table.rows.append([card.cell(key, (key,)), card.value(key)])
    card.card.tables.append(table)
    card.card.icon = "other"
    return card.card


# --- what took part, from the participants block --------------------------------


_PARTICIPANTS_SCHEMA = "imswitch.recording-participants/1"
_PARTICIPANTS_KEYS = ("Participants:json", "Participants:schema")


def _structured(value: Any) -> Any:
    """``value`` as a Python structure: ImSwitch's prefixed JSON and plain JSON
    text decoded, anything else as :func:`_plain` leaves it."""
    value = _plain(value)
    if isinstance(value, str) and value.strip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _participants(attrs: Attrs) -> dict | None:
    """The decoded ``Participants:json`` block, None for a file without one
    (every file written before it) or with one of another schema or unreadable."""
    if "Participants:json" not in attrs:
        return None
    block = _structured(attrs.get("Participants:json"))
    if not isinstance(block, dict) or block.get("schema") != _PARTICIPANTS_SCHEMA:
        return None
    return block


def _entries(block: dict | None, field_name: str) -> list[dict]:
    entries = block.get(field_name) if block else None
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def _participant_names(block: dict | None, field_name: str) -> set[str] | None:
    """Names listed under ``field_name`` of the block; None without a block."""
    if block is None or not isinstance(block.get(field_name), list):
        return None
    return {str(entry.get("name")) for entry in _entries(block, field_name) if entry.get("name") is not None}


def _gated_names(block: dict | None) -> set[str]:
    """Lasers the scan gated that emitted no light (``scan.gated_without_power``)."""
    scan = block.get("scan") if block else None
    names = scan.get("gated_without_power") if isinstance(scan, dict) else None
    return {str(name) for name in names} if isinstance(names, list) else set()


def _only_participants(card: _Card, devices: dict[str, dict[str, str]], category: str, names: set[str] | None,
                       *, keep_all_if_none_match: bool = False, gated: set[str] = frozenset()) -> dict[str, dict[str, str]]:
    """``devices`` reduced to ``names`` (the block's), the rest named in one
    field with all their raw keys. Without a block, ``devices`` unchanged."""
    if names is None:
        return devices
    kept = {name: entries for name, entries in devices.items() if name in names}
    if keep_all_if_none_match and not kept:
        return devices
    left_out = {name: entries for name, entries in devices.items() if name not in kept}
    for group, text, note in (
            ({n: e for n, e in left_out.items() if n in gated}, "Gate driven, no light",
             "The scan drove these lines, but each laser was off at zero power: no light was emitted."),
            ({n: e for n, e in left_out.items() if n not in gated}, "Not part of this recording",
             f"The file's participants block does not list them; their {category}:* keys are kept in the file.")):
        if group:
            keys = [key for entries in group.values() for key in entries.values()]
            card.field(text, card.cell(", ".join(group), keys, note=note))
    return kept


def _laser_line(card: _Card, entry: dict, attrs: Attrs) -> tuple[str, list[str]]:
    name = str(entry.get("name"))
    wl_key = f"Laser:{name}:Wavelength"
    nm, _note = laser_wavelength(name, attrs.get(wl_key) if wl_key in attrs else None)
    unit = unit_name(entry.get("units")) if entry.get("units") else ""
    parts = []
    enabled = entry.get("enabled")
    how = []
    if enabled is True:
        how.append("on")
    elif enabled is False:
        how.append("off")
    fired = entry.get("fired_by_scan")
    if fired is True:
        how.append("fired by the scan")
    elif fired is None and enabled is not True:
        how.append("scan use unknown")
    if entry.get("power_for"):
        how.append("sets the power of " + ", ".join(str(n) for n in entry["power_for"]))
    if how:
        parts.append(", ".join(how))
    if nm is not None:
        parts.append(f"{format_number(nm)} nm")
    value, scan_value = _number(entry.get("value")), _number(entry.get("scan_value"))
    control = entry.get("scan_power_control")
    follows = entry.get("scan_value_follows_live")
    if fired and control == "ao":
        parts.append("power set per line step by analog output")
    elif fired and scan_value is not None and follows is not True:
        parts.append(f"scan power {_with_unit(scan_value, unit)}"
                     + (f", live {_with_unit(value, unit)}" if value is not None else ""))
    elif value is not None:
        parts.append(f"power {_with_unit(value, unit)}")
    if control and control != "ao":
        parts.append(f"{control} control")
    keys = [wl_key] if wl_key in attrs else []
    return "; ".join(parts) or "no details", keys


def _took_part(self, card: _Card, context: RecordingContext) -> None:
    block = context.participants
    if block is None:
        return
    attrs = card.attrs
    used_keys = tuple(key for key in _PARTICIPANTS_KEYS if key in attrs)
    for key in used_keys:
        card.used.add(key)

    def cell(text: str, *extra: str, **kwargs) -> SummaryCell:
        return card.cell(text, (*used_keys[:1], *extra), **kwargs)

    if block.get("detector"):
        card.field("Detector", cell(str(block["detector"])))
    scan = block.get("scan") if isinstance(block.get("scan"), dict) else {}
    if scan.get("took_part") is True:
        fired = scan.get("fired_devices")
        text = "ran" if not fired else f"ran, fired {', '.join(str(d) for d in fired)}"
        card.field("Scan", cell(text))
    elif scan.get("took_part") is False:
        card.field("Scan", cell("did not take part"))
    lasers = _entries(block, "lasers")
    if isinstance(block.get("lasers"), list):
        if not lasers:
            gated_names = scan.get("gated_without_power") or []
            card.field("Lasers", cell(
                "none emitted light" if gated_names else "none took part"))
        for entry in lasers:
            text, keys = _laser_line(card, entry, attrs)
            card.field(f"Laser {entry.get('name')}", cell(text, *keys))
    gated = scan.get("gated_without_power") or []
    if gated:
        card.field("Gate driven, no light", cell(
            ", ".join(str(n) for n in gated),
            note="The scan drove these gate lines, but each laser was off at zero power: no light was emitted, so they are not counted as fired."))
    positioners = _entries(block, "positioners")
    if positioners:
        def label(entry):
            name, axis = str(entry.get("name")), str(entry.get("axis"))
            return name if axis == name else f"{name} {axis}"
        scanned = [label(e) for e in positioners if e.get("scanned") is True]
        unknown = [label(e) for e in positioners if e.get("scanned") is None]
        still = [label(e) for e in positioners if e.get("scanned") is False]
        if scanned:
            card.field("Scanned", cell(", ".join(dict.fromkeys(scanned))))
        if still:
            card.field("Positioned only", cell(", ".join(dict.fromkeys(still)),
                                               note="Their position at the start is recorded; the scan did not move them."))
        if unknown:
            card.field("Scan use unknown", cell(", ".join(dict.fromkeys(unknown))))


ImSwitchRecordingReader._took_part = _took_part


# --- SLM, focus lock, setup mode ------------------------------------------------


def _keys_of(attrs: Attrs, prefix: str) -> list[str]:
    return [key for key in attrs.keys() if key.startswith(prefix)]


def _flat_text(value: Any) -> str:
    return "none" if value is None else str(value)


def _focal_lengths(raw: Any) -> str | None:
    value = _structured(raw)
    if value is None:
        return "none exposed"
    if not isinstance(value, Mapping):
        return None
    if not value:
        return "none exposed"
    parts = []
    for section, focal in value.items():
        number = _number(focal)
        parts.append(f"{section} {_with_unit(number, 'mm')}" if number is not None else f"{section} {raw_text(focal)}")
    return ", ".join(parts)


def _section_pattern_text(record: Any) -> str:
    """One SLM section's displayed state in a few words."""
    if not isinstance(record, Mapping):
        return raw_text(record)
    parts = []
    patterns = record.get("patterns")
    if isinstance(patterns, Mapping):
        items = patterns.get("items") if isinstance(patterns.get("items"), Mapping) else {}
        if items:
            parts.append(("patterns " if patterns.get("active") else "patterns off (not shown): ") + ", ".join(map(str, items)))
    cgh = record.get("cgh")
    if isinstance(cgh, Mapping) and cgh.get("active"):
        parts.append(f"hologram {cgh.get('target')}" if cgh.get("target") else "hologram on")
    aberrations = record.get("aberrations")
    if isinstance(aberrations, Mapping) and aberrations.get("active"):
        terms = aberrations.get("items") if isinstance(aberrations.get("items"), Mapping) else {}
        parts.append(f"aberrations ({len(terms)} term{'' if len(terms) == 1 else 's'})" if terms else "aberrations on")
    corrections = record.get("corrections")
    if isinstance(corrections, Mapping):
        on = [str(name) for name, value in corrections.items() if value is True]
        if on:
            parts.append("corrections " + ", ".join(on))
    return "; ".join(parts) or "nothing displayed"


def _patterns_text(raw: Any) -> str | None:
    value = _structured(raw)
    if value is None:
        return "not recorded for this mode (see the configuration)"
    if not isinstance(value, Mapping):
        return None
    if not value:
        return "no sections"
    return " | ".join(f"{section}: {_section_pattern_text(record)}" for section, record in value.items())


def _slm_card(card: _Card) -> None:
    attrs = card.attrs
    names: dict[str, dict[str, str]] = {}
    for key in _keys_of(attrs, "SLM:"):
        parts = key.split(":")
        if len(parts) == 3:
            names.setdefault(parts[1], {})[parts[2]] = key
    if not names:
        return
    known = (("ControlMode", "Control mode", None), ("ConfigName", "Configuration", _flat_text),
             ("FocalLengths", "Focal lengths", _focal_lengths), ("ObservationPlane", "Observation plane", _flat_text),
             ("Patterns", "Patterns", _patterns_text))
    several = len(names) > 1
    if not several:
        card.field("SLM", card.cell(next(iter(names)), ()))
    for name, entries in sorted(names.items()):
        for attr, label, formatter in known:
            if attr not in entries:
                continue
            key = entries[attr]
            cell = card.value(key, (lambda raw: _flat_text(_plain(raw))) if formatter is None else formatter)
            if attr == "ConfigName" and "ConfigPath" in entries:
                path = _plain(attrs.get(entries["ConfigPath"]))
                cell = card.cell(cell.text, (key, entries["ConfigPath"]), cell.raw,
                                 note=f"File: {path}" if path else "No configuration file is loaded.")
            card.field(f"{name}: {label}" if several else label, cell)
        if "ConfigPath" in entries and "ConfigName" not in entries:
            card.field(f"{name}: Configuration file" if several else "Configuration file",
                       card.value(entries["ConfigPath"], lambda raw: _flat_text(_plain(raw))))


def _focus_lock_card(card: _Card) -> None:
    attrs = card.attrs
    if not any(key in attrs for key in ("FocusLock:State", "FocusLock:Locked", "FocusLock:SetPoint")):
        return
    card.field_if("State", "FocusLock:State")
    card.field_if("Locked", "FocusLock:Locked", _yes_no)
    if "FocusLock:SetPoint" in attrs:
        unit = unit_name(_plain(attrs.get("FocusLock:SetPointUnit"))) if "FocusLock:SetPointUnit" in attrs else ""

        def point(raw):
            value = _plain(raw)
            if value is None:
                return "none held"
            number = _number(value)
            return _with_unit(number, unit) if number is not None else None
        cell = card.value("FocusLock:SetPoint", point)
        if "FocusLock:SetPointUnit" in attrs:
            cell = _with_keys(card, cell, "FocusLock:SetPointUnit")
        card.field("Set point", cell)


def _setup_mode_card(card: _Card) -> None:
    attrs = card.attrs
    if "SetupMode:LastApplied" not in attrs:
        return
    value = _structured(attrs.get("SetupMode:LastApplied"))
    if isinstance(value, Mapping):
        if not value:
            card.field("Last applied", card.cell("no mode applied", ("SetupMode:LastApplied",), value))
        for group, mode in value.items():
            card.field(str(group), card.cell(_flat_text(mode), ("SetupMode:LastApplied",), mode))
        card.card.notes.append("The mode last applied cleanly in each group; a control changed by hand afterwards "
                               "does not clear it.")
    else:
        card.field("Last applied", card.value("SetupMode:LastApplied"))



# --- reading an ImProcess result ------------------------------------------------


@dataclass
class _SourceEntry:
    node_id: str
    name: str
    path: str
    dataset: str
    via: list[str]
    verified: bool | None
    recorded: bool
    attrs: Attrs

    @property
    def title(self) -> str:
        name = Path(self.path).name if self.path else (self.name or self.node_id)
        return f"{name} ({self.dataset})" if self.dataset else name


def _verification(entry: _SourceEntry) -> str:
    if not entry.recorded:
        return NOT_RECORDED
    if entry.verified is True:
        return "metadata verified"
    if entry.verified is False:
        return "not verified (does not match the recorded digest)"
    return "not verified (no digest recorded)"


def default_source_index(entries: Sequence[Any]) -> int:
    """The original recording among a result's sources: the longest ``via``.

    ``provenance.source_metadata`` lists a saved file the result was loaded
    from (no ``via``) and, behind it, the recording(s) that file was made from,
    each with ``via`` naming the saved file(s) in between. The entry reached
    through the most saved files is the one nothing else was made from.
    """
    best, best_length = 0, -1
    for index, entry in enumerate(entries):
        via = getattr(entry, "via", None) if not isinstance(entry, Mapping) else entry.get("via")
        length = len(via or ())
        recorded = getattr(entry, "recorded", True) if not isinstance(entry, Mapping) else True
        if recorded and length > best_length:
            best, best_length = index, length
    return best


class ImProcessResultReader:
    """A processed result: Image + Processing for the result itself, and the
    original recording(s) handed to :class:`ImSwitchRecordingReader`."""

    name = "improcess-result"

    def __init__(self, recording_reader: ImSwitchRecordingReader | None = None):
        self.recording_reader = recording_reader or ImSwitchRecordingReader()

    def summarise(self, tree: _Tree, found: "_ResultSource") -> MetadataSummary:
        summary = MetadataSummary(reader=self.name, title=tree.root.name)
        own = found.own
        used: set[str] = set(found.consumed)
        image = _build("Image", own, lambda card: _image_from_result(card, found), used)
        if image is not None:
            summary.cards.append(image)
        entries = found.entries()
        processing = _build("Processing", own, lambda card: _processing(card, found, entries), used)
        if processing is not None:
            summary.cards.append(processing)
        summary.keys = tuple(own.keys())
        summary.consumed = frozenset(used & set(summary.keys))
        summary.other = tuple(sorted(key for key in summary.keys if key not in used))
        other = _other_card(own, summary.other, "Other (this result)")
        if other is not None:
            summary.cards.append(other)
        for entry in entries:
            if not entry.recorded:
                continue
            context = RecordingContext(attrs=entry.attrs, label=entry.title, describe_image=False,
                                       detector=entry.dataset if "/" not in (entry.dataset or "") else "")
            context.detector = (_text(entry.attrs.get("recording:detector_name"))
                                or _text(entry.attrs.get("detector_name")) or context.detector)
            summary.sections.append(self.recording_reader.section(
                context, heading=f"Original recording: {entry.title}"))
        recorded = [entry for entry in entries if entry.recorded]
        summary.default_section = default_source_index(recorded) if recorded else 0
        summary.selector_label = "Recording" if len(summary.sections) > 1 else ""
        if entries and not recorded:
            summary.notes.append("The original recording's metadata was not recorded: this result's "
                                 "provenance was written before ImSwitch kept it.")
        return summary


@dataclass
class _ResultSource:
    """What the tree says about a result: its own keys, its graph or history,
    the recordings it names, and the image itself."""

    own: Attrs
    graph: dict | None = None
    history: list = field(default_factory=list)
    recordings: list[_SourceEntry] | None = None     # in-session: from the tree
    image: dict = field(default_factory=dict)
    consumed: set[str] = field(default_factory=set)
    carrier_paths: dict[tuple[str, str], str] = field(default_factory=dict)
    node_paths: dict[str, str] = field(default_factory=dict)

    def entries(self) -> list[_SourceEntry]:
        if self.recordings is not None:
            return self.recordings
        return _entries_from_graph(self)


def _entries_from_graph(found: _ResultSource) -> list[_SourceEntry]:
    from imswitch.improcess.model.provenance import source_metadata, source_nodes

    graph = found.graph
    if not isinstance(graph, dict):
        return []
    try:
        recorded = source_metadata(graph)
    except Exception:
        recorded = {}
    by_path = {str(description.get("path") or ""): node_id for node_id, description in source_nodes(graph)}
    entries = []
    seen = set()
    for node_id, description in source_nodes(graph):
        seen.add(node_id)
        entry = recorded.get(node_id)
        attrs = Attrs()
        if entry is not None:
            for key, value in (entry.get("attrs") or {}).items():
                attrs.add(str(key), value, found.carrier_paths.get((node_id, str(key)), found.node_paths.get(node_id, "")))
        entries.append(_SourceEntry(
            node_id=node_id, name=str(description.get("name") or ""), path=str(description.get("path") or ""),
            dataset=str(description.get("dataset") or ""), via=[], verified=(entry or {}).get("attrs_verified"),
            recorded=entry is not None, attrs=attrs))
    for node_id, entry in recorded.items():
        if node_id in seen:
            continue
        via = [str(item) for item in entry.get("via") or []]
        anchor = found.node_paths.get(by_path.get(via[0], ""), "") if via else ""
        attrs = Attrs()
        for key, value in (entry.get("attrs") or {}).items():
            attrs.add(str(key), value, anchor)
        entries.append(_SourceEntry(
            node_id=node_id, name=str(entry.get("name") or ""), path=str(entry.get("path") or ""),
            dataset=str(entry.get("dataset") or ""), via=via, verified=entry.get("attrs_verified"),
            recorded=True, attrs=attrs))
    return entries


def _image_from_result(card: _Card, found: _ResultSource) -> None:
    image = found.image
    shape = image.get("shape")
    labels = image.get("labels")
    scales = {}
    for index, (size, unit, keys) in (image.get("scales") or {}).items():
        scales[index] = (size, unit, keys)
        card.used.update(key for key in keys if key in card.attrs)
    card.used.update(key for key in image.get("used", ()) if key in card.attrs)
    if image.get("kind") and str(image["kind"]) != "image":
        card.field("Kind", card.cell(str(image["kind"]), image.get("kind_keys", ())))
    _image_table(card, shape=shape, dtype=image.get("dtype", ""), labels=labels,
                 label_keys=image.get("label_keys", ()), scales=scales,
                 scale_missing_keys=image.get("scale_missing_keys", ()))
    if shape is None and not image.get("kind"):
        card.card.notes.append("This result is not an image array.")


def _params_text(params: Any, limit: int = 90) -> str:
    if not isinstance(params, Mapping) or not params:
        return "—"
    parts = []
    for key, value in params.items():
        if isinstance(value, float):
            text = format_number(value)
        elif isinstance(value, (Mapping, list, tuple)):
            text = json.dumps(value, default=str)
            if len(text) > 30:
                text = text[:27] + "…"
        else:
            text = str(value)
        parts.append(f"{key} {text}")
    joined = ", ".join(parts)
    return joined if len(joined) <= limit else joined[: limit - 1] + "…"


def _processing(card: _Card, found: _ResultSource, entries: list[_SourceEntry]) -> None:
    from imswitch.improcess.model.provenance import derive_history

    graph = found.graph
    nodes = graph.get("nodes", {}) if isinstance(graph, dict) else {}
    history = derive_history(graph) if isinstance(graph, dict) and nodes else list(found.history or [])
    table = SummaryTable(["#", "Step", "Parameters", "Plugin version"])
    history_keys = tuple(key for key in ("provenance", "processing_history") if key in card.attrs)
    for index, step in enumerate(history, start=1):
        if not isinstance(step, Mapping):
            continue
        node = nodes.get(step.get("step_id")) if isinstance(nodes, Mapping) else None
        version = (node or {}).get("plugin_version") if isinstance(node, Mapping) else None
        label = str(step.get("label") or step.get("operation") or "?")
        path = found.node_paths.get(str(step.get("step_id") or ""), "")
        cells = [SummaryCell(str(index)), SummaryCell(label, step.get("operation"), history_keys, (path,) if path else ()),
                 SummaryCell(_params_text(step.get("params")), step.get("params"), history_keys, (path,) if path else ())]
        cells.append(SummaryCell(str(version), version, history_keys, (path,) if path else ()) if version
                     else SummaryCell(NOT_RECORDED, None, history_keys, missing=True))
        table.rows.append(cells)
    card.used.update(history_keys)
    if table.rows:
        card.card.tables.append(table)
    else:
        card.card.notes.append("No processing steps recorded.")
    for entry in entries:
        anchor = found.node_paths.get(entry.node_id, "")
        text = f"from {entry.title} — {_verification(entry)}"
        if entry.via:
            text += " (via " + " → ".join(Path(item).name for item in entry.via) + ")"
        status = "ok" if entry.recorded and entry.verified is True else ("warn" if entry.recorded else "")
        card.field("Made from", SummaryCell(text, entry.path, history_keys, (anchor,) if anchor else (),
                                            missing=not entry.recorded, status=status))
    if not entries:
        card.field("Made from", SummaryCell(NOT_RECORDED, None, history_keys, missing=True))


# --- finding a result in a tree -----------------------------------------------


def _result_in_session(tree: _Tree) -> _ResultSource | None:
    """A tree from ``metadata_tree_from_result``."""
    result = tree.by_path.get("/result")
    if result is None:
        return None
    own = Attrs()
    for node in _attribute_children(result):
        own.add(f"result:{node.name}", node.value, node.path)
    for node in _attribute_children(tree.by_path.get("/metadata")):
        own.add(node.name, node.value, node.path)
    found = _ResultSource(own=own)
    graph_node = tree.by_path.get("/provenance/graph")
    if graph_node is not None and isinstance(graph_node.value, dict):
        found.graph = graph_node.value
    history_node = tree.by_path.get("/provenance/history")
    if history_node is not None and isinstance(history_node.value, list):
        found.history = history_node.value
    for node_id in (found.graph or {}).get("nodes", {}) if isinstance(found.graph, dict) else ():
        path = f"/provenance/graph/nodes/{node_id}"
        if path in tree.by_path:
            found.node_paths[node_id] = path
    found.recordings = _recordings_in_session(tree)
    # The image itself.
    values = {node.name: node.value for node in _attribute_children(result)}
    shape = _numbers(values.get("shape"))
    shape = tuple(int(n) for n in shape) if shape else None
    ndim = len(shape) if shape else 0
    labels = _axis_labels_of(values.get("axis_labels"), ndim) if shape else None
    unit = unit_name(values.get("scale_unit"))
    scales_list = _numbers(values.get("axis_scales")) or []
    scales = {}
    if shape and len(scales_list) == ndim:
        for index, size in enumerate(scales_list):
            if labels and labels[index] in ("T", "C"):
                continue
            keys = ("result:axis_scales",) + (("result:scale_unit",) if unit else ())
            scales[index] = (size, unit, keys)
    found.image = {
        "shape": shape, "dtype": str(_plain(values.get("dtype")) or ""), "labels": labels,
        "label_keys": ("result:axis_labels",), "scales": scales,
        "scale_missing_keys": ("result:axis_scales",), "kind": _text(values.get("kind")),
        "kind_keys": ("result:kind",),
        "used": ("result:shape", "result:dtype", "result:axis_labels", "result:axis_scales",
                 "result:scale_unit", "result:kind", "result:type"),
    }
    return found


def _recordings_in_session(tree: _Tree) -> list[_SourceEntry]:
    group = tree.by_path.get(RECORDING_METADATA_PATH)
    if group is None:
        return []
    entries = []
    for child in group.children:
        node_id = child.path.rsplit("/", 1)[-1]
        if node_id.startswith("!"):
            continue
        if child.kind == KIND_INFO:
            entries.append(_SourceEntry(node_id, child.name, "", "", [], None, False, Attrs()))
            continue
        about = {node.name: node.value for node in _attribute_children(child)}
        attrs = Attrs()
        section = next((node for node in child.children if node.path == f"{child.path}/attrs"), None)
        for node in _attribute_children(section):
            attrs.add(node.name, node.value, node.path)
        via = [part.strip() for part in str(about.get("via") or "").split(" -> ") if part.strip()]
        verified = about.get("attributes match the recorded digest")
        entries.append(_SourceEntry(
            node_id=node_id, name=child.name, path=str(about.get("path") or ""),
            dataset=str(about.get("dataset") or ""), via=via,
            verified=None if verified is None else bool(verified), recorded=True, attrs=attrs))
    return entries


def _document_in_tree(tree: _Tree):
    """The provenance document a saved result carries, and the carrier node."""
    from imswitch.improcess.model.provenance_io import _document_from_ome_xml, _document_from_payload

    root = {node.name: node for node in tree.root_attributes()}
    if "provenance" in root or "processing_history" in root:
        payload = {}
        for key in ("provenance", "processing_history"):
            if key in root:
                payload[key] = _plain(root[key].value)
        try:
            document = _document_from_payload(payload)
        except Exception:
            document = None
        if document is not None and (document.graph is not None or document.history):
            return document, root.get("provenance") or root.get("processing_history")
    ome = root.get("ome_metadata")
    if ome is not None and isinstance(_plain(ome.value), str):
        try:
            document = _document_from_ome_xml(_plain(ome.value))
        except Exception:
            document = None
        if document is not None and (document.graph is not None or document.history):
            return document, ome
    for node in tree.by_path.values():
        if node.kind == KIND_ATTRIBUTE and node.name == "ImageDescription" and node.path.startswith("Series/"):
            text = _plain(node.value)
            if not isinstance(text, str) or not text.lstrip().startswith("{"):
                continue
            try:
                document = _document_from_payload(text)
            except Exception:
                continue
            if document.graph is not None or document.history:
                return document, node
    return None, None


def _result_in_file(tree: _Tree, document=None) -> _ResultSource | None:
    carrier = None
    if document is None:
        document, carrier = _document_in_tree(tree)
    if document is None:
        return None
    own = Attrs()
    for node in tree.root_attributes():
        own.add(node.name, node.value, node.path)
    items = [item for item in _data_items(tree)]
    item = items[0] if items else None
    if item is not None:
        for key in item.attrs.keys():
            if key not in own:
                own.add(key, item.attrs.get(key), item.attrs.paths.get(key, ""))
    found = _ResultSource(own=own, graph=document.graph if isinstance(document.graph, dict) else None,
                          history=list(document.history or []))
    if carrier is not None:
        found.consumed.add(carrier.name)
        prefix = carrier.path
        pattern = re.compile(r"(?:^|/)graph/nodes/([^/]+)(?:/source/attrs/([^/]+))?$")
        for path in tree.by_path:
            if not path.startswith(prefix):
                continue
            match = pattern.search(path)
            if match:
                node_id, key = match.groups()
                if key is None:
                    found.node_paths.setdefault(node_id, path)
                else:
                    found.carrier_paths[(node_id, key)] = path
    for key in ("provenance", "processing_history"):
        if key in own:
            found.consumed.add(key)
    found.image = _file_image(tree, item, own)
    return found


def _file_image(tree: _Tree, item: _DataItem | None, own: Attrs) -> dict:
    """Axes and calibration of a saved result's array (HDF5, OME-Zarr, OME-TIFF)."""
    image: dict = {"used": ()}
    if item is not None:
        shape, dtype = item.shape, item.dtype
        ndim = len(shape) if shape else 0
        labels, label_keys = None, ()
        for key in ("axis_labels", "axes"):
            if key in own and shape:
                labels = _axis_labels_of(own.get(key), ndim)
                if labels:
                    label_keys = (key,)
                    break
        scales: dict = {}
        used = list(label_keys)
        if "element_size_um" in own and shape:
            card = _Card("", own)
            scales = _element_size_scales(card, "element_size_um", labels, ndim)
            used += ["element_size_um", "scale_unit"] if scales else []
        ome = own.get("ome")
        ngff = _plain(ome) if ome is not None else None
        if not scales and isinstance(ngff, Mapping) and shape:
            multiscales = ngff.get("multiscales")
            if isinstance(multiscales, list) and multiscales and isinstance(multiscales[0], Mapping):
                axes = multiscales[0].get("axes") or []
                datasets = multiscales[0].get("datasets") or []
                if len(axes) == ndim:
                    labels = [str(axis.get("name", "?")).upper() for axis in axes if isinstance(axis, Mapping)]
                    label_keys = ("ome",)
                    scale = None
                    if datasets and isinstance(datasets[0], Mapping):
                        for transform in datasets[0].get("coordinateTransformations") or []:
                            if isinstance(transform, Mapping) and transform.get("type") == "scale":
                                scale = _numbers(transform.get("scale"))
                    if scale and len(scale) == ndim:
                        for index, axis in enumerate(axes):
                            if isinstance(axis, Mapping) and axis.get("type") == "space":
                                scales[index] = (scale[index], unit_name(axis.get("unit")), ("ome",))
                    used.append("ome")
        image.update(shape=shape, dtype=dtype, labels=labels, label_keys=label_keys, scales=scales,
                     scale_missing_keys=("element_size_um",), used=tuple(used))
        return image
    # OME-TIFF: the series and the OME Pixels element.
    series = next((node for path, node in sorted(tree.by_path.items())
                   if path.startswith("Series/") and path.count("/") == 1), None)
    if series is None:
        return image
    shape, dtype = _parse_array_detail(series.detail)
    values = {node.name: node.value for node in _attribute_children(series)}
    labels = _axis_labels_of(values.get("axes"), len(shape)) if shape else None
    scales = {}
    pixels = tree.by_path.get("ome_metadata/OME/Image/Pixels")
    if pixels is not None and isinstance(pixels.value, Mapping) and labels:
        for name in ("Z", "Y", "X"):
            size = _number(pixels.value.get(f"PhysicalSize{name}"))
            if size is not None and name in labels:
                unit = unit_name(pixels.value.get(f"PhysicalSize{name}Unit") or "µm")  # OME's default
                scales[labels.index(name)] = (size, unit, ("ome_metadata",))
    image.update(shape=shape, dtype=dtype, labels=labels, label_keys=(), scales=scales,
                 scale_missing_keys=("ome_metadata",), used=("ome_metadata",) if scales else ())
    return image


# --- recognising and summarising -----------------------------------------------


class _RecordingFileReader:
    """Registry entry: a file holding ImSwitch recordings (one section per
    detector array)."""

    name = ImSwitchRecordingReader.name

    def __init__(self):
        self.reader = ImSwitchRecordingReader()

    def recognise(self, tree: _Tree, context: dict) -> Any:
        items = [item for item in _data_items(tree) if _is_imswitch_item(item)]
        return items or _tiff_items(tree) or None

    def summarise(self, tree: _Tree, items: list[_DataItem], context: dict) -> MetadataSummary:
        summary = MetadataSummary(reader=self.name, title=tree.file_name())
        for item in items:
            # An older file names no detector; its array is named after one.
            name = item.label.strip("/").split("/")[-1]
            detector = name if any(key.startswith(f"Detector:{name}:") for key in item.attrs.keys()) else ""
            recording = RecordingContext(attrs=item.attrs, label=item.label, shape=item.shape, dtype=item.dtype,
                                         file_format=tree.file_format(), detector=detector, image=item.image)
            summary.sections.append(self.reader.section(recording))
        hint = str(context.get("dataset") or "")
        if hint:
            for index, item in enumerate(items):
                if item.label == hint or item.label.split("/")[-1] == hint or item.array.path == hint:
                    summary.default_section = index
                    break
        summary.selector_label = "Detector" if len(summary.sections) > 1 else ""
        return summary


class _ResultReaderEntry:
    """Registry entry: an ImProcess result, in the session or saved."""

    name = ImProcessResultReader.name

    def __init__(self):
        self.reader = ImProcessResultReader()

    def recognise(self, tree: _Tree, context: dict) -> Any:
        found = _result_in_session(tree)
        if found is None:
            found = _result_in_file(tree, context.get("document"))
        return found

    def summarise(self, tree: _Tree, found: _ResultSource, context: dict) -> MetadataSummary:
        return self.reader.summarise(tree, found)


#: Tried in order; the first that recognises the tree summarises it. A result
#: is tried first: a saved result is a file too, but what matters about it is
#: its processing and the recording it came from.
READERS: list[Any] = [_ResultReaderEntry(), _RecordingFileReader()]


def recognise(tree: MetadataNode | None, *, document=None, dataset: str | None = None):
    """``(reader, found)`` for the first reader that knows ``tree``, else None.

    ``document`` is a provenance document read from outside the tree (a CSV's
    companion JSON); ``dataset`` the data item the panel is showing, so a
    multi-detector file opens on it.
    """
    if tree is None:
        return None
    index = _Tree(tree)
    context = {"document": document, "dataset": dataset}
    for reader in READERS:
        try:
            found = reader.recognise(index, context)
        except Exception:
            found = None
        if found:
            return reader, found, index, context
    return None


def summarise(tree: MetadataNode | None, *, document=None, dataset: str | None = None) -> MetadataSummary | None:
    """The summary of ``tree``, or None when no reader recognises it."""
    recognised = recognise(tree, document=document, dataset=dataset)
    if recognised is None:
        return None
    reader, found, index, context = recognised
    try:
        return reader.summarise(index, found, context)
    except Exception:  # noqa: BLE001 - a summary is a convenience, the raw tree stays
        return None


# --- plain text -------------------------------------------------------------------


def _table_lines(table: SummaryTable, indent: str = "  ") -> list[str]:
    rows = [table.columns] + [[_plain_cell(cell) for cell in row] for row in table.rows]
    widths = [max(len(row[i]) if i < len(row) else 0 for row in rows) for i in range(len(table.columns))]
    lines = []
    for number, row in enumerate(rows):
        lines.append(indent + "  ".join(text.ljust(widths[i]) for i, text in enumerate(row)).rstrip())
        if number == 0:
            lines.append(indent + "  ".join("-" * width for width in widths))
    return lines


def _plain_cell(cell: SummaryCell) -> str:
    """A value as plain text: its qualifier in brackets, a status as a mark
    (the colour the panel gives it does not survive a clipboard)."""
    mark = {"ok": "✓ ", "warn": "⚠ "}.get(cell.status, "") if not cell.missing else ""
    return mark + cell.full_text


def _card_lines(card: SummaryCard) -> list[str]:
    lines = [card.title]
    if card.error:
        lines.append(f"  {card.error}")
    width = max((len(label) for label, _ in card.fields), default=0)
    for label, cell in card.fields:
        lines.append(f"  {label.ljust(width)}  {_plain_cell(cell)}")
    for table in card.tables:
        if card.fields or len(card.tables) > 1:
            lines.append("")
        lines.extend(_table_lines(table))
    for note in card.notes:
        lines.append(f"  {note}")
    return lines


def summary_to_text(summary: MetadataSummary, section: int | None = None) -> str:
    """The summary as aligned plain text, for a lab notebook.

    ``section`` picks the recording shown (default: the summary's default);
    the other recordings are named but not repeated.
    """
    lines = [f"Summary: {summary.title}", ""]
    for note in summary.notes:
        lines += [note, ""]
    for card in summary.cards:
        lines += _card_lines(card) + [""]
    if summary.sections:
        index = summary.default_section if section is None else section
        index = min(max(index, 0), len(summary.sections) - 1)
        chosen = summary.sections[index]
        if chosen.heading:
            lines += [chosen.heading, "=" * len(chosen.heading), ""]
        elif len(summary.sections) > 1:
            heading = f"{summary.selector_label or 'Section'}: {chosen.label}"
            lines += [heading, "=" * len(heading), ""]
        if len(summary.sections) > 1:
            others = [item.label for i, item in enumerate(summary.sections) if i != index]
            lines += [f"(also in this source: {', '.join(others)})", ""]
        for card in chosen.cards:
            lines += _card_lines(card) + [""]
    return "\n".join(lines).rstrip() + "\n"


def summary_to_dict(summary: MetadataSummary) -> dict:
    """JSON-safe form of the summary (the Export's ``summary`` section)."""

    def card_dict(card: SummaryCard) -> dict:
        out: dict[str, Any] = {"title": card.title}
        if card.fields:
            out["fields"] = [{"label": label, "value": cell.full_text, "keys": list(cell.keys)}
                             for label, cell in card.fields]
        if card.tables:
            out["tables"] = [{"columns": table.columns,
                              "rows": [[cell.full_text for cell in row] for row in table.rows]}
                             for table in card.tables]
        if card.notes:
            out["notes"] = list(card.notes)
        if card.error:
            out["error"] = card.error
        return out

    return {
        "reader": summary.reader,
        "title": summary.title,
        "notes": list(summary.notes),
        "cards": [card_dict(card) for card in summary.cards],
        "sections": [{"label": section.label, "heading": section.heading,
                      "cards": [card_dict(card) for card in section.cards]} for section in summary.sections],
    }


__all__ = [
    "Attrs",
    "CARD_ICONS",
    "ImProcessResultReader",
    "ImSwitchRecordingReader",
    "MetadataSummary",
    "NOT_RECORDED",
    "READERS",
    "RecordingContext",
    "SummaryCard",
    "SummaryCell",
    "SummarySection",
    "SummaryTable",
    "default_source_index",
    "laser_wavelength",
    "recognise",
    "summarise",
    "summary_to_dict",
    "summary_to_text",
]


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
