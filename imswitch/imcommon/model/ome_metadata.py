"""Format-agnostic OME image metadata, shared by ImControl and ImProcess.

One :class:`OmeImageMeta` describes an image once and is then serialized into
whichever container is being written:

- OME-TIFF  -> :meth:`OmeImageMeta.tiff_metadata`
- OME-NGFF  -> :meth:`OmeImageMeta.ngff_ome_metadata` (spec 0.5)
- HDF5      -> Fiji ``element_size_um`` plus embedded OME-XML

It lives in imcommon because both halves of the application write images and
must agree on what the axes and scales mean. A recording and a reconstruction
that disagreed about their own calibration would be two files that cannot be
compared -- which is the whole reason for having one vocabulary. The
recording-specific parts (RecMode mapping, per-mode axis layout) stay with the
recorder in :mod:`imswitch.imcontrol.model.managers.recording_metadata`.

No imswitch imports: this module is pure data plus serialization.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import json

import numpy as np

#: OME UnitsLength for micrometer, and UnitsTime for second.
_SPACE_UNIT = '\u00b5m'

#: Micrometres per unit, for the length units results and viewers use.
_MICROMETRES_PER_UNIT = {
    'nm': 1e-3, 'nanometer': 1e-3, 'nanometre': 1e-3,
    'um': 1.0, '\u00b5m': 1.0, '\u03bcm': 1.0, 'micrometer': 1.0, 'micrometre': 1.0,
    'micron': 1.0, 'microns': 1.0,
    'mm': 1e3, 'millimeter': 1e3, 'millimetre': 1e3, 'cm': 1e4,
    'm': 1e6, 'meter': 1e6, 'metre': 1e6,
}


def micrometres_per_unit(unit) -> 'float | None':
    """How many micrometres one ``unit`` is, or ``None`` for a unit that is
    not a length (``px``, ``''``): a scale in that unit cannot be converted."""
    return _MICROMETRES_PER_UNIT.get(str(unit or '').strip().lower())
_OME_NAMESPACE = "http://www.openmicroscopy.org/Schemas/OME/2016-06"
#: Namespace of the one MapAnnotation ImSwitch attaches to an image: the
#: acquisition layout, recording outcome and any other key/value metadata
#: that OME's standard image fields have no place for.
_IMSWITCH_ANNOTATION_NAMESPACE = "https://imswitch.org/ns/acquisition-metadata/1"
_TIME_UNIT = 's'

#: Namespace for ImSwitch's own OME StructuredAnnotations.
ANNOTATION_NAMESPACE = 'https://imswitch.readthedocs.io/ome/annotations'

#: The one annotation key that is free text rather than a key/value pair: what
#: the operator typed about this session ("BFP power was 10 mW at 405 nm").
NOTE_KEY = 'note'
#: The shared-attribute category notes are stored under; a raw attribute with
#: this prefix is a note the recording manager has already mapped.
_RAW_NOTE_PREFIX = 'notes:'

@dataclass(frozen=True)
class OmeAxis:
    """A single OME axis: ``name`` in {x,y,z,t,c}, ``type`` in {space,time,channel}."""
    name: str
    type: str
    unit: Optional[str] = None


@dataclass
class OmeImageMeta:
    """Format-agnostic description of one recorded image (one detector)."""
    name: str
    axes: List[OmeAxis]
    scale: List[float]                 # physical size per axis, same order as ``axes``
    dtype: Optional[np.dtype] = None
    channels: List[Dict[str, Any]] = field(default_factory=list)
    acquisition_time: Optional[str] = None
    annotations: Dict[str, Any] = field(default_factory=dict)
    #: Stage position of this image as ``(x, y, z)`` in micrometres, or None.
    #: OME's standard place for "where on the sample was this taken", written as
    #: ``Plane/@PositionX|Y|Z`` in OME-XML and as a ``translation`` coordinate
    #: transformation in OME-NGFF. This is what makes a set of tiles a
    #: reconstructable mosaic rather than unrelated images.
    stage_position_um: Optional[Tuple[float, float, float]] = None
    #: Whether the ``t`` axis is a timed series whose scale is its measured or
    #: commanded interval in seconds. False for a ``t`` axis that only wraps
    #: the data (the recorder's one-frame axis around a snap or an assembled
    #: scan image), for the frames of a scan, and for a series whose interval
    #: nobody declared. Such an axis still needs a scale entry in OME-NGFF,
    #: which stays 1.0, but OME-XML gets no ``TimeIncrement``: an optional
    #: attribute left out says "unknown", a 1.0 written there says one second.
    time_interval_known: bool = True

    def __post_init__(self):
        if len(self.axes) != len(self.scale):
            raise ValueError(
                f'axes ({len(self.axes)}) and scale ({len(self.scale)}) length mismatch')

    @property
    def axes_string(self) -> str:
        """Upper-case axis string, e.g. ``'TYX'`` (the form tifffile expects)."""
        return ''.join(a.name.upper() for a in self.axes)

    def padded_to(self, ndim: int) -> 'OmeImageMeta':
        """Return a copy whose axes/scale match ``ndim``.

        Missing leading dimensions follow OME's ``T, C, Z, Y, X`` order. The
        axes already present keep the order of the data they describe.
        This matters for scan-driven detector frames shaped ``(T, C, Y, X)``,
        where ``C`` represents separately retained line-step planes.
        """
        axes = list(self.axes)
        scale = list(self.scale)
        missing = max(0, ndim - len(axes))
        existing = {axis.name for axis in axes}
        candidates = [
            OmeAxis('t', 'time', _TIME_UNIT),
            OmeAxis('c', 'channel'),
            OmeAxis('z', 'space', _SPACE_UNIT),
        ]
        additions = [
            axis for axis in candidates if axis.name not in existing
        ][:missing]
        while len(additions) < missing:
            additions.insert(0, OmeAxis('t', 'time', _TIME_UNIT))
        canonical = {'t': 0, 'c': 1, 'z': 2, 'y': 3, 'x': 4}
        ranks = [canonical.get(axis.name, 99) for axis in axes]
        axes = additions + axes
        scale = [1.0] * len(additions) + scale
        # An added axis takes its OME place among the present ones (a
        # recorded ``T, Y, X`` stream with line-step planes is ``T, C, Y, X``),
        # but only when the present axes are in OME order themselves: sorting
        # would otherwise relabel data that was written in another order.
        if ranks == sorted(ranks) and len(set(ranks)) == len(ranks):
            ordered = sorted(
                zip(axes, scale),
                key=lambda item: canonical.get(item[0].name, 99),
            )
            axes = [item[0] for item in ordered]
            scale = [item[1] for item in ordered]
        if len(axes) > ndim:
            axes = axes[len(axes) - ndim:]
            scale = scale[len(scale) - ndim:]
        # A ``t`` added here is the container's wrapper, not a time series.
        timed = self.time_interval_known and not any(
            axis.name == 't' for axis in additions)
        return OmeImageMeta(self.name, axes, scale, self.dtype, self.channels,
                            self.acquisition_time, self.annotations,
                            self.stage_position_um, timed)

    # ---- serializers -------------------------------------------------------

    def annotation_metadata(self) -> Dict[str, Any]:
        """OME annotation entries for :attr:`annotations`.

        The ``note`` entry is free text a human wrote, so it becomes the OME
        ``Description`` -- the field Fiji's image properties and OMERO both
        show as the image's own description, and the only place in OME-TIFF
        where a sentence like "BFP power was 10 mW" belongs. Everything else
        is a key/value pair, which is what ``MapAnnotation`` is for.

        Empty values are dropped rather than written as empty elements: a note
        the operator cleared is not a note.
        """
        if not self.annotations:
            return {}

        md: Dict[str, Any] = {}
        note = self.annotations.get(NOTE_KEY)
        if note is not None and str(note).strip():
            md['Description'] = str(note)

        # Everything else is a key/value pair: the acquisition layout and
        # recording outcome the storers curate, the scan-axis provenance the
        # TIFF storer merges from the shared attributes, and any further
        # note. Values that are not text go as JSON, so a list of device
        # names comes back as a list. A raw ``notes:*`` attribute is the same
        # note ``annotationsFromAttrs`` already mapped, so it is not repeated.
        pairs = {}
        for key, value in self.annotations.items():
            key = str(key)
            if key == NOTE_KEY or key.startswith(_RAW_NOTE_PREFIX) or value is None:
                continue
            text = _annotation_text(value)
            if text == '':
                continue
            pairs[key] = text
        if pairs:
            md['MapAnnotation'] = {'Namespace': ANNOTATION_NAMESPACE, **pairs}
        return md

    def tiff_metadata(self, shape: Optional[Sequence[int]] = None) -> Dict[str, Any]:
        """``metadata=`` dict for ``tifffile.imwrite(..., ome=True, metadata=...)``.

        Pass the shape of the array being written whenever stage positions are
        attached: OME records one position per plane, and tifffile indexes that
        list per plane, so a 3D tile written with a single-entry list raises
        ``IndexError: list index out of range for attribute 'PositionX'``.
        """
        md: Dict[str, Any] = {'axes': self.axes_string}
        for axis, size in zip(self.axes, self.scale):
            if axis.name == 'x':
                md['PhysicalSizeX'] = float(size); md['PhysicalSizeXUnit'] = axis.unit
            elif axis.name == 'y':
                md['PhysicalSizeY'] = float(size); md['PhysicalSizeYUnit'] = axis.unit
            elif axis.name == 'z':
                md['PhysicalSizeZ'] = float(size); md['PhysicalSizeZUnit'] = axis.unit
            elif axis.name == 't' and self.time_interval_known:
                md['TimeIncrement'] = float(size); md['TimeIncrementUnit'] = axis.unit
        if self.channels:
            md['Channel'] = {'Name': [c.get('name', self.name) for c in self.channels]}
        md.update(self.annotation_metadata())
        md.update(self.plane_position_metadata(shape))
        return md

    def n_planes(self, shape: Optional[Sequence[int]] = None) -> int:
        """Number of OME planes: the product of every non-YX dimension.

        ``shape`` is the array actually being written and is authoritative.
        The axis list says which dimensions exist but not how many samples
        each holds -- the scale list carries physical sizes, not counts -- so
        the plane count genuinely cannot be derived from the metadata alone.
        This used to return a hardcoded ``1`` regardless, which is right for a
        single-plane snap and wrong for every Z stack: a 5-plane tile got one
        stage-position entry where tifffile indexes five.

        Without a shape the only safe answer is still one plane.
        """
        if shape is None:
            return 1
        planes = 1
        for size in tuple(int(s) for s in shape)[:-2]:
            planes *= max(1, size)
        return max(1, planes)

    def plane_position_metadata(
        self, shape: Optional[Sequence[int]] = None
    ) -> Dict[str, Any]:
        """``Plane`` position entries for tifffile's OME metadata dict.

        OME records stage position per *plane*, so the values are lists, one
        entry per plane of ``shape``. Empty when no position is known, which
        keeps the metadata identical to before for every non-tiled recording.
        """
        if self.stage_position_um is None:
            return {}
        x, y, z = self.stage_position_um
        n = self.n_planes(shape)
        plane: Dict[str, Any] = {
            'PositionX': [float(x)] * n,
            'PositionXUnit': [_SPACE_UNIT] * n,
            'PositionY': [float(y)] * n,
            'PositionYUnit': [_SPACE_UNIT] * n,
        }
        if z is not None:
            plane['PositionZ'] = [float(z)] * n
            plane['PositionZUnit'] = [_SPACE_UNIT] * n
        return {'Plane': plane}

    def ngff_ome_metadata(self, path: str = '0', ndim: Optional[int] = None) -> Dict[str, Any]:
        """The ``ome`` group attribute for OME-NGFF 0.5 (``zarr.json`` ``attributes.ome``).

        Single-resolution image: one dataset at ``path`` (default ``'0'``).
        ``ndim`` pads/truncates the axes to match the stored array's rank -- some
        stores always carry a leading frame axis (e.g. a 2D snap stored as
        ``(1, Y, X)``), so a leading ``t`` axis (scale 1) is prepended as needed.
        NGFF requires a scale entry for every axis, so a ``t`` axis whose
        interval is unknown (:attr:`time_interval_known` False) carries 1.0.
        """
        src = self.padded_to(ndim) if ndim is not None else self
        axes_objs = list(src.axes)
        scale = [float(s) for s in src.scale]

        axes = []
        for a in axes_objs:
            entry: Dict[str, Any] = {'name': a.name, 'type': a.type}
            if a.unit:
                entry['unit'] = 'micrometer' if a.unit == _SPACE_UNIT else (
                    'second' if a.unit == _TIME_UNIT else a.unit)
            axes.append(entry)
        transforms: List[Dict[str, Any]] = [{'type': 'scale', 'scale': scale}]
        if src.stage_position_um is not None:
            # OME-NGFF places a tile in the mosaic with a translation transform,
            # in the same physical units as the scale. Axis order follows the
            # axes list, so a leading t/c axis translates by zero.
            x, y, z = src.stage_position_um
            by_name = {'x': float(x), 'y': float(y), 'z': float(z or 0.0)}
            transforms.append({
                'type': 'translation',
                'translation': [by_name.get(a.name, 0.0) for a in axes_objs],
            })

        return {
            'version': '0.5',
            'multiscales': [{
                'name': self.name,
                'axes': axes,
                'datasets': [{
                    'path': path,
                    'coordinateTransformations': transforms,
                }],
            }],
        }

    def element_size_um(self) -> List[float]:
        """Fiji/ilastik ``element_size_um`` triplet ``[z, y, x]`` (HDF5 interop).

        In micrometres, whatever unit the axes carry: a result scaled in
        nanometres (MoNaLISA's are) used to write its 40 nm pitch as 40 µm
        here, and every reader of the attribute took it at its word.
        """
        by_name = {a.name: (s, a.unit) for a, s in zip(self.axes, self.scale)}
        out = []
        for name in ('z', 'y', 'x'):
            scale, unit = by_name.get(name, (1.0, None))
            out.append(float(scale) * (micrometres_per_unit(unit) or 1.0))
        return out


def build_ome_xml(
    meta: 'OmeImageMeta',
    shape: Sequence[int],
    plane: Optional[Dict[str, Any]] = None,
) -> str:
    """ASCII-safe OME-XML string for a data array of ``shape`` described by ``meta``.

    Used where OME metadata can't be written natively at stream time and must be
    injected/embedded after the fact: OME-TIFF finalize (``tifffile.tiffcomment``)
    and HDF5. ``len(shape)`` must equal ``len(meta.axes)`` -- the leading axes
    collapse into the OME plane count. Non-ASCII units (``µ``) are emitted as XML
    character references so the string is valid in a 7-bit-ASCII TIFF tag.
    """
    import tifffile  # lazy: only needed when actually serializing

    shp = tuple(int(s) for s in shape)
    ny, nx = shp[-2], shp[-1]
    planecount = 1
    for s in shp[:-2]:
        planecount *= int(s)
    stored = (planecount, 1, 1, ny, nx, 1)  # tifffile StoredShape 6-tuple

    md: Dict[str, Any] = {}
    for axis, size in zip(meta.axes, meta.scale):
        if axis.name == 'x':
            md['PhysicalSizeX'] = float(size); md['PhysicalSizeXUnit'] = axis.unit
        elif axis.name == 'y':
            md['PhysicalSizeY'] = float(size); md['PhysicalSizeYUnit'] = axis.unit
        elif axis.name == 'z':
            md['PhysicalSizeZ'] = float(size); md['PhysicalSizeZUnit'] = axis.unit
        elif axis.name == 't' and meta.time_interval_known:
            md['TimeIncrement'] = float(size); md['TimeIncrementUnit'] = axis.unit

    # Same channel serialization as tiff_metadata(): this XML REPLACES the
    # description tifffile wrote natively (stream finalize always; snap
    # always), so dropping channels here would strip e.g. the laser name.
    # tifffile requires exactly SizeC names, and SizeC comes from the FINAL
    # axes/shape, not from the channel list: a retained line-step scan is
    # stored TCYX with SizeC = n_linesteps while meta.channels has one entry
    # per detector. Those extra C planes are line-steps of the SAME physical
    # channel, so a single name is replicated across them; any other
    # mismatch omits the Channel mapping (names that don't describe every C
    # plane must not fail the finalize -- that lost the whole OME-XML).
    if meta.channels:
        names = [c.get('name', meta.name) for c in meta.channels]
        size_c = 1
        for axis, size in zip(meta.axes, shp):
            if axis.name == 'c':
                size_c = int(size)
        if len(names) == 1 and size_c > 1:
            names = names * size_c
        if len(names) == size_c:
            md['Channel'] = {'Name': names}

    md.update(meta.annotation_metadata())
    md.update(meta.plane_position_metadata(shp))
    if plane:
        # Further per-plane attributes (``DeltaT``), one entry per plane,
        # beside any stage position already there.
        md['Plane'] = {**dict(md.get('Plane') or {}), **dict(plane)}

    dtype = str(np.dtype(meta.dtype)) if meta.dtype is not None else 'uint16'
    xml = tifffile.OmeXml()
    xml.addimage(dtype, shp, stored, axes=meta.axes_string, **md)
    # Annotations went in through addimage (Description, MapAnnotation), so
    # the document tifffile produced is the document.
    return xml.tostring().encode('ascii', 'xmlcharrefreplace').decode('ascii')


def _annotation_json_default(value: Any):
    """Normalize values ``json`` can't encode natively, at ANY nesting depth.

    Shared attributes carry raw detector/scan parameter values -- NumPy
    arrays and scalars, possibly nested in lists or dicts -- and a recording
    must never fail over its metadata, so the last resort is ``str``.
    """
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _annotation_text(value: Any) -> str:
    """One MapAnnotation value as text: strings as they are, the rest as JSON.

    tifffile writes every ``<M>`` value through its XML escaper, which wants
    a string, and a reader wants the scan-axis provenance (lists of device
    names) back as data rather than as a Python repr.
    """
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    if isinstance(value, np.generic):
        value = value.item()
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True, default=_annotation_json_default)


__all__ = ['OmeAxis', 'OmeImageMeta', 'build_ome_xml', 'ANNOTATION_NAMESPACE',
           'NOTE_KEY', '_SPACE_UNIT', '_TIME_UNIT', 'micrometres_per_unit']
