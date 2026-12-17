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
import logging
import xml.etree.ElementTree as ET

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
_logger = logging.getLogger(__name__)

_OME_NAMESPACE = "http://www.openmicroscopy.org/Schemas/OME/2016-06"
_XSI_NAMESPACE = "http://www.w3.org/2001/XMLSchema-instance"
#: Where the pixels an OME-XML document describes are stored.
CONTAINER_TIFF = 'tiff'
CONTAINER_HDF5 = 'hdf5'
CONTAINER_ZARR = 'zarr'
#: Prefix of a mapping that HDF5 stores as JSON text (SharedAttributes'
#: ``JSON_ATTR_PREFIX``; repeated here because this module imports no imswitch).
_JSON_ATTR_PREFIX = '__imswitch_json__:'
#: ID prefixes that belong to one image and are renumbered with it.
_PER_IMAGE_ID_PREFIXES = frozenset(
    {'Image', 'Pixels', 'Channel', 'Instrument', 'Detector', 'LightSource'})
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


@dataclass(frozen=True)
class OmeLaser:
    """One laser that took part in an image. OME's ``Laser`` has no name
    attribute, so ``name`` (the setup's name of the laser) only orders the
    list: lasers are written in the order they are given here."""
    name: str
    wavelength_nm: Optional[float] = None


@dataclass(frozen=True)
class OmeInstrument:
    """What OME's ``Instrument`` can say about one image: the detector that
    produced it and the lasers that took part. Only values somebody declared;
    a field that is ``None`` is left out of the file."""
    detector_model: Optional[str] = None
    lasers: Tuple[OmeLaser, ...] = ()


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
    #: Whether the ``z`` axis's scale is a step somebody declared. False when
    #: nobody did: the scale is then NGFF's required placeholder 1.0, OME-XML
    #: gets no ``PhysicalSizeZ`` (left out says "unknown"; 1.0 would say one
    #: micrometre), and the OME-NGFF axis carries no unit.
    z_step_known: bool = True
    #: The detector and the lasers of this image, for OME's ``Instrument``,
    #: or None when nothing is known (see :func:`typed_ome_fields`).
    instrument: Optional[OmeInstrument] = None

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
                            self.stage_position_um, timed,
                            z_step_known=self.z_step_known and not any(
                                axis.name == 'z' for axis in additions),
                            instrument=self.instrument)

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
            elif axis.name == 'z' and self.z_step_known:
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
        interval is unknown (:attr:`time_interval_known` False) carries 1.0
        and no unit: it stays type ``time`` but does not claim seconds.
        """
        src = self.padded_to(ndim) if ndim is not None else self
        axes_objs = list(src.axes)
        scale = [float(s) for s in src.scale]

        axes = []
        for a in axes_objs:
            entry: Dict[str, Any] = {'name': a.name, 'type': a.type}
            if a.unit and not (a.name == 't' and a.type == 'time'
                               and not src.time_interval_known) \
                    and not (a.name == 'z' and not src.z_step_known):
                # A ``t`` axis whose interval nobody declared is a sequence,
                # not a clock: its scale 1.0 is NGFF's required placeholder
                # and must not read as "one second" -- so no unit is claimed.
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
    *,
    container: str = CONTAINER_TIFF,
) -> str:
    """ASCII-safe OME-XML string for a data array of ``shape`` described by ``meta``.

    Used where OME metadata can't be written natively at stream time and must be
    injected/embedded after the fact: OME-TIFF finalize (``tifffile.tiffcomment``),
    HDF5 and the ``OME/METADATA.ome.xml`` of a Zarr store. ``len(shape)`` must
    equal ``len(meta.axes)`` -- the leading axes collapse into the OME plane
    count. Non-ASCII units (``µ``) are emitted as XML character references so
    the string is valid in a 7-bit-ASCII TIFF tag.

    ``container`` says where the pixels are. ``'tiff'`` (the default) describes
    the planes of the TIFF the string is embedded in (a ``TiffData`` block).
    Any other value names the software-side container (``'hdf5'``, ``'zarr'``):
    the pixels are then not in a TIFF, so the document says ``MetadataOnly``
    and names ImSwitch, not tifffile, as its creator.

    The image carries its typed fields where ``meta`` knows them: its name,
    ``AcquisitionDate``, and an ``Instrument`` with the detector and lasers of
    :attr:`OmeImageMeta.instrument`. Every channel refers to the detector;
    it refers to a laser only when exactly one took part, because OME allows
    one light source per channel. Lasers are written in the order given, which
    is the order of the participants block: OME's ``Laser`` has no name.
    """
    text = _tifffile_ome_xml(meta, shape, plane)
    root = ET.fromstring(text)
    try:
        _apply_typed_fields(root, meta)
    except Exception:  # noqa: BLE001 - metadata must never cost the image
        # The file keeps what tifffile built: axes, sizes and annotations,
        # without the typed fields.
        _logger.warning(
            'Could not add the typed OME fields; writing the OME-XML without them',
            exc_info=True)
        root = ET.fromstring(text)
    if container != CONTAINER_TIFF:
        _describe_pixels_elsewhere(root)
    return _ome_xml_text(root)


def _tifffile_ome_xml(
    meta: 'OmeImageMeta',
    shape: Sequence[int],
    plane: Optional[Dict[str, Any]] = None,
) -> str:
    """The OME-XML tifffile builds for one image: sizes, channels, planes and
    annotations. :func:`build_ome_xml` adds what tifffile has no slot for."""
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
        elif axis.name == 'z' and meta.z_step_known:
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


# ---------------------------------------------------------------------------
# Typed OME fields
# ---------------------------------------------------------------------------

def _q(tag: str) -> str:
    return f'{{{_OME_NAMESPACE}}}{tag}'


def _ome_xml_text(root: 'ET.Element') -> str:
    ET.register_namespace('', _OME_NAMESPACE)
    ET.register_namespace('xsi', _XSI_NAMESPACE)
    return ET.tostring(root, encoding='unicode').encode(
        'ascii', 'xmlcharrefreplace').decode('ascii')


def _apply_typed_fields(root: 'ET.Element', meta: 'OmeImageMeta') -> None:
    """Write name, acquisition date and instrument of ``meta`` into the one
    image of ``root``, in the element order the OME schema asks for."""
    image = root.find(_q('Image'))
    if image is None:
        return
    if meta.name:
        image.set('Name', str(meta.name))
    date = xsd_datetime(meta.acquisition_time)
    if date is not None and image.find(_q('AcquisitionDate')) is None:
        element = ET.Element(_q('AcquisitionDate'))
        element.text = date
        image.insert(0, element)

    instrument = meta.instrument
    if instrument is None:
        return
    node = ET.Element(_q('Instrument'), {'ID': 'Instrument:0'})
    # Schema order inside Instrument: light sources, then detectors.
    for index, laser in enumerate(instrument.lasers):
        attributes = {'ID': f'LightSource:0:{index}'}
        if laser.wavelength_nm is not None and float(laser.wavelength_nm) > 0:
            attributes['Wavelength'] = repr(float(laser.wavelength_nm))
            attributes['WavelengthUnit'] = 'nm'
        ET.SubElement(node, _q('Laser'), attributes)
    attributes = {'ID': 'Detector:0:0'}
    if instrument.detector_model:
        attributes['Model'] = str(instrument.detector_model)
    ET.SubElement(node, _q('Detector'), attributes)
    root.insert(list(root).index(image), node)

    pixels = image.find(_q('Pixels'))
    reference = ET.Element(_q('InstrumentRef'), {'ID': 'Instrument:0'})
    image.insert(list(image).index(pixels) if pixels is not None else len(image),
                 reference)
    if pixels is None:
        return
    for channel in pixels.findall(_q('Channel')):
        # Schema order inside Channel: LightSourceSettings, DetectorSettings.
        channel.insert(0, ET.Element(_q('DetectorSettings'), {'ID': 'Detector:0:0'}))
        if len(instrument.lasers) == 1:
            # OME allows one light source per channel. With several lasers
            # none is picked: they stay listed in the Instrument.
            channel.insert(0, ET.Element(
                _q('LightSourceSettings'), {'ID': 'LightSource:0:0'}))


def _describe_pixels_elsewhere(root: 'ET.Element') -> None:
    """Make ``root`` describe pixels that are not in a TIFF: ``MetadataOnly``
    in place of the ``TiffData`` blocks, and ImSwitch as the creator."""
    root.set('Creator', _creator())
    for pixels in root.iter(_q('Pixels')):
        blocks = pixels.findall(_q('TiffData'))
        if not blocks:
            continue
        position = list(pixels).index(blocks[0])
        for block in blocks:
            pixels.remove(block)
        pixels.insert(position, ET.Element(_q('MetadataOnly')))


def _creator() -> str:
    try:
        from importlib.metadata import version
        return f'ImSwitch2 {version("imswitch2")}'
    except Exception:  # noqa: BLE001 - not installed as a distribution
        return 'ImSwitch2'


def xsd_datetime(value: Any) -> Optional[str]:
    """``value`` as the ISO 8601 text OME's ``AcquisitionDate`` holds, or
    ``None`` when it is not a date and time."""
    if isinstance(value, bytes):
        value = value.decode('utf-8', 'replace')
    if isinstance(value, datetime):
        return value.isoformat()
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def _mapping(value: Any) -> Dict[str, Any]:
    """A mapping attribute as a dict: a dict, JSON text, or the JSON text
    HDF5 stores with the ``__imswitch_json__:`` prefix."""
    if isinstance(value, dict):
        return value
    if isinstance(value, bytes):
        value = value.decode('utf-8', 'replace')
    if isinstance(value, str):
        text = value[len(_JSON_ATTR_PREFIX):] if value.startswith(
            _JSON_ATTR_PREFIX) else value
        try:
            decoded = json.loads(text)
        except ValueError:
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return {}


def _positive_number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) and number > 0 else None


def typed_ome_fields(
    detector_name: str,
    attrs: Optional[Dict[str, Any]],
    participants: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """The typed OME fields the attributes of one recorded detector give.

    ``attrs`` is the flat ``'Category:key'`` dict a file is written with,
    ``participants`` its decoded participants block
    (``imswitch.recording-participants/1``) or ``None`` for a file without
    one. Returns ``acquisition_time`` (``acquisition:start_time``, or ``None``)
    and ``instrument`` (an :class:`OmeInstrument`, or ``None``).

    Only declared values are used, nothing is guessed:

    - the detector's model is ``Detector:<name>:Model``, else the model the
      setup inventory holds for it;
    - the lasers are those of the participants block, in its order, each with
      the wavelength the setup inventory declares for it. A gated laser and
      its power device (``power_device`` / ``power_for`` in the block) are one
      beam and make one ``Laser``: the power device, with the gate's
      wavelength when it declares none. Without the block nobody said which
      lasers took part, so none is listed;
    - no objective: the setup file has no field for one.
    """
    attrs = attrs or {}
    inventory = _mapping(attrs.get('setup:inventory'))

    model = attrs.get(f'Detector:{detector_name}:Model')
    if isinstance(model, bytes):
        model = model.decode('utf-8', 'replace')
    if model is None or not str(model).strip():
        model = (_mapping(_mapping(inventory.get('detectors')).get(detector_name))
                 .get('model'))
    model = str(model).strip() if model is not None and str(model).strip() else None

    entries = [entry for entry in (participants or {}).get('lasers') or []
               if isinstance(entry, dict) and entry.get('name')]
    listed = {str(entry['name']) for entry in entries}
    # A gated laser and its power device are one beam: the power device is
    # the light source, the gate is dropped (OME's ``Laser`` has no name or
    # description to carry it). The gate's wavelength stands in when the
    # power device declares none.
    gateOf: Dict[str, str] = {}
    for entry in entries:
        device = entry.get('power_device')
        if device and str(device) in listed and str(device) != str(entry['name']):
            gateOf[str(device)] = str(entry['name'])

    lasers: List[OmeLaser] = []
    known = _mapping(inventory.get('lasers'))
    for entry in entries:
        name = str(entry['name'])
        if entry.get('power_device') and str(entry['power_device']) in listed:
            continue        # the gate: its power device is the light source
        wavelength = _positive_number(_mapping(known.get(name)).get('wavelength'))
        if wavelength is None and name in gateOf:
            wavelength = _positive_number(
                _mapping(known.get(gateOf[name])).get('wavelength'))
        lasers.append(OmeLaser(name, wavelength))

    took_part = participants is not None or model is not None
    return {
        'acquisition_time': xsd_datetime(attrs.get('acquisition:start_time')),
        'instrument': (OmeInstrument(detector_model=model, lasers=tuple(lasers))
                       if took_part else None),
    }


def merge_ome_xml(documents: Sequence[str]) -> str:
    """One OME-XML document holding the images of ``documents``, in order.

    For the ``OME/METADATA.ome.xml`` of a Zarr store, which lists one image
    per image group in the order of the store's ``series``. The IDs of every
    document are renumbered so they stay unique: image ``n`` owns
    ``Image:n``, ``Pixels:n``, ``Channel:n:*``, ``Instrument:n``,
    ``Detector:n:*`` and ``LightSource:n:*``.
    """
    if not documents:
        raise ValueError('merge_ome_xml needs at least one document')
    merged: Optional[ET.Element] = None
    instruments: List[ET.Element] = []
    images: List[ET.Element] = []
    annotations: List[ET.Element] = []
    for text in documents:
        root = ET.fromstring(text)
        if merged is None:
            merged = ET.Element(root.tag, dict(root.attrib))
        offset = len(images)
        renamed: Dict[str, str] = {}
        for element in root.iter():
            identifier = element.get('ID')
            if identifier is None or identifier in renamed:
                continue
            parts = identifier.split(':')
            if len(parts) < 2 or not parts[1].isdigit():
                continue
            if parts[0] in _PER_IMAGE_ID_PREFIXES:
                parts[1] = str(int(parts[1]) + offset)
            elif parts[0] == 'Annotation':
                parts[1] = str(int(parts[1]) + len(annotations))
            else:
                continue
            renamed[identifier] = ':'.join(parts)
        for element in root.iter():
            identifier = element.get('ID')
            if identifier in renamed:
                element.set('ID', renamed[identifier])
        instruments.extend(root.findall(_q('Instrument')))
        images.extend(root.findall(_q('Image')))
        for block in root.findall(_q('StructuredAnnotations')):
            annotations.extend(list(block))
    assert merged is not None
    merged.extend(instruments)
    merged.extend(images)
    if annotations:
        ET.SubElement(merged, _q('StructuredAnnotations')).extend(annotations)
    return _ome_xml_text(merged)


def ome_xml_image_count(text: str) -> int:
    """How many images an OME-XML document describes."""
    return len(ET.fromstring(text).findall(_q('Image')))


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


__all__ = ['OmeAxis', 'OmeImageMeta', 'OmeInstrument', 'OmeLaser',
           'build_ome_xml', 'merge_ome_xml', 'ome_xml_image_count',
           'typed_ome_fields', 'xsd_datetime',
           'CONTAINER_TIFF', 'CONTAINER_HDF5', 'CONTAINER_ZARR',
           'ANNOTATION_NAMESPACE',
           'NOTE_KEY', '_SPACE_UNIT', '_TIME_UNIT', 'micrometres_per_unit']
