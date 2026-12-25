"""Restore an ImProcess-saved result without routing it through raw data."""

from __future__ import annotations

from pathlib import Path
import json


from imswitch.improcess.model.DataObj import DataObj
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.model.provenance import PROVENANCE_KEY
from imswitch.improcess.model.provenance_io import read_provenance


def _decode_annotation(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def _tiff_description_payload(path: Path) -> dict:
    """Return the JSON Description payload written by ImProcess TIFF saves."""
    import tifffile
    from xml.etree import ElementTree

    with tifffile.TiffFile(str(path)) as handle:
        ome = getattr(handle, "ome_metadata", None)
        if ome:
            try:
                root = ElementTree.fromstring(ome)
                for node in root.iter():
                    if node.tag.rsplit("}", 1)[-1] != "Description" or not node.text:
                        continue
                    value = _decode_annotation(node.text)
                    if isinstance(value, dict):
                        return value
            except ElementTree.ParseError:
                pass
        try:
            value = _decode_annotation(handle.pages[0].description)
        except Exception:
            value = None
        return value if isinstance(value, dict) else {}


def read_saved_result_metadata(path: str | Path, backing=None) -> dict:
    """Read persisted result annotations needed after restoring a saved result.

    HDF5/Zarr expose ImProcess annotations as attributes; TIFF carries them in
    the JSON Image/OME Description.  Values written as JSON text are decoded
    back to their structured form.
    """
    path = Path(path).expanduser().resolve()
    metadata = {}
    owned_backing = None
    if backing is None and not path.name.lower().endswith((".tif", ".tiff")):
        datasets = list(DataObj.getDatasetNames(str(path)))
        dataset_name = (
            "data" if "data" in datasets else
            "0" if "0" in datasets else
            datasets[0] if len(datasets) == 1 else None
        )
        if dataset_name is not None:
            owned_backing = DataObj(path.name, dataset_name, path=str(path))
            owned_backing.checkAndOpenData()
            backing = owned_backing
    try:
        attrs = getattr(backing, "attrs", None) if backing is not None else None
        if isinstance(attrs, dict):
            for key in ("monalisa_calibration",):
                if key in attrs:
                    metadata[key] = _decode_annotation(attrs[key])
        if "monalisa_calibration" not in metadata and path.name.lower().endswith((".tif", ".tiff")):
            payload = _tiff_description_payload(path)
            if "monalisa_calibration" in payload:
                metadata["monalisa_calibration"] = _decode_annotation(payload["monalisa_calibration"])
        return metadata
    finally:
        if owned_backing is not None:
            owned_backing.checkAndUnloadData()


def _display_name(path: Path, document) -> str:
    """Name used when a saved result is restored into Reconstruction objects.

    The artifact record is authoritative for files written by current ImProcess.
    Older Session files did not store the original result name; for those, the
    saved filename is a much better reconstruction-object label than the
    provenance plugin label (``MoNaLISA``), which describes how it was made but
    not which result object this is.
    """
    artifact = document.artifact or {}
    original = artifact.get("result_name")
    if original:
        return str(original)

    name = path.name
    for suffix in (".ome.zarr", ".ome.tiff", ".ome.tif", ".hdf5", ".tiff", ".zarr", ".h5", ".tif"):
        if name.lower().endswith(suffix):
            return name[: -len(suffix)]
    return path.stem


def _container_loaders() -> dict:
    """Result-marker layout -> the reader of a file laid out that way."""
    from imswitch.improcess.model.measurement_result import (
        MEASUREMENT_LAYOUT, MeasurementResult,
    )
    from imswitch.improcess.model.points_table_result import (
        POINTS_TABLE_LAYOUT, PointsTableResult,
    )
    from imswitch.improcess.model.tracks_result import TRACKS_LAYOUT, TracksResult
    from imswitch.improcess.model.value_result import ROW_LAYOUT, _RowResult

    return {
        MEASUREMENT_LAYOUT: MeasurementResult.read_container,
        POINTS_TABLE_LAYOUT: PointsTableResult.read_container,
        ROW_LAYOUT: _RowResult.read_container,
        TRACKS_LAYOUT: TracksResult.read_container,
    }


def _load_localization_table(path: Path):
    """A localization table saved by ImProcess (or Picasso) as HDF5, or None.

    A Session autosaves localization results as HDF5; without this they came
    back through the image path as a picture of the table's columns.
    """
    if path.suffix.lower() not in (".h5", ".hdf5"):
        return None
    from imswitch.improcess.analysis.smlm_import import (
        read_localizations, sniff_localization_format,
    )

    try:
        fmt = sniff_localization_format(path)
    except Exception:
        return None
    if fmt not in ("imswitch-hdf5", "picasso-hdf5"):
        return None
    try:
        return read_localizations(path, name=_display_name(path, read_provenance(path)))
    except Exception as exc:
        raise ValueError(
            f"{path.name} is a saved localization table, but could not be read: {exc}"
        ) from exc


def _load_non_image_result(path: Path, document):
    """A saved result that is not an image, as the type that wrote it.

    ``None`` when the file is an image (or not something this recognises), so
    the image path below handles it. Recognised by the result marker; an
    HDF5 points table written before the marker existed is recognised by its
    layout.
    """
    from imswitch.improcess.model.container_io import open_container, read_marker
    from imswitch.improcess.model.result_io import format_for_path

    fmt = format_for_path(path, default="")
    if fmt not in ("hdf5", "zarr"):
        return None
    from contextlib import ExitStack

    with ExitStack() as stack:
        try:
            container = stack.enter_context(open_container(path, fmt, "r"))
        except Exception:
            # Not a container this can open at all: the image path below
            # reports it, in the words it always has.
            return None
        marker = read_marker(container) or {}
        layout = str(marker.get("layout") or "")
        if not layout and "coordinates" in container.array_names() \
                and "axis_names" in container.attr_names():
            from imswitch.improcess.model.points_table_result import POINTS_TABLE_LAYOUT

            layout = POINTS_TABLE_LAYOUT
        loader = _container_loaders().get(layout)
        if loader is None:
            return None
        # From here the file has said what it is, so a failure to read it is
        # reported as that and not as "no image in this file".
        try:
            result = loader(container, name=_display_name(path, document))
        except Exception as exc:
            raise ValueError(
                f"{path.name} is a saved {marker.get('type') or layout} result, "
                f"but could not be read: {exc}"
            ) from exc
        identity = {
            key: container.attr(key)
            for key in ("result_uid", "dataset_uid", "coordinate_space_uid")
        }
        lineage = container.json_attr("lineage")
    for key, value in identity.items():
        if value:
            setattr(result, key, str(value))
    if isinstance(lineage, (list, tuple)):
        result.lineage = tuple(str(item) for item in lineage)
    if document.graph is not None:
        result.metadata[PROVENANCE_KEY] = document.graph
    return result


def _as_curve(result: ArrayProcessingResult, backing):
    """``result`` as the curve it was saved from, when it was one.

    A curve is written by the image writer as a one-axis array with
    ``kind = "curve"`` beside it; read back as an image it would be offered
    every image filter and have nowhere to draw.
    """
    kind = _decode_annotation((getattr(backing, "attrs", None) or {}).get("kind"))
    if kind != "curve" or len(getattr(result.data, "shape", ())) != 1:
        return result
    import numpy as np

    from imswitch.improcess.model.curve_result import CurveResult

    return CurveResult(
        result.name,
        np.asarray(result.data[...]),
        list(result.axis_labels or []) or None,
        axis_scales=list(result.axis_scales or []) or None,
        scale_unit=str(result.scale_unit or "px"),
        metadata=dict(result.metadata),
    )


def load_saved_result(
    path: str | Path, *, session_origin: str | None = None
):
    """Restore a saved result as a ``ProcessingResult`` of the kind it was.

    An image comes back lazy. This is intentionally separate from FileIO's
    raw-data loader: a backing ``DataObj`` is used only as the existing
    container/metadata reader; it is retained on the returned result so an
    HDF5 handle stays alive while the lazy array is in the reconstruction
    list. A table, points, a value or an event is read whole and holds no
    file open; so is a curve.
    """
    path = Path(path).expanduser().resolve()
    document = read_provenance(path)
    restored = _load_non_image_result(path, document)
    if restored is None:
        restored = _load_localization_table(path)
    if restored is not None:
        return _mark_restored(restored, path, session_origin)
    datasets = list(DataObj.getDatasetNames(str(path)))
    if not datasets:
        raise ValueError(f"{path.name} contains no image dataset")
    # ImProcess generic result writers use ``data`` in HDF5 and ``0`` in
    # OME-Zarr. HDF5 time-lapse results may additionally carry ``t_seconds``;
    # that coordinate dataset is metadata, not a second reconstruction image.
    if "data" in datasets:
        dataset_name = "data"
    elif "0" in datasets:
        dataset_name = "0"
    elif len(datasets) == 1:
        dataset_name = datasets[0]
    else:
        raise ValueError(
            f"{path.name} contains {len(datasets)} datasets and no canonical saved-result image"
        )

    backing = DataObj(path.name, dataset_name, path=str(path))
    backing.checkAndOpenData()
    data = backing.data_handle
    if data is None:
        raise ValueError(f"Could not open image data in {path.name}")

    metadata = read_saved_result_metadata(path, backing)
    assembly = (document.artifact or {}).get("result_assembly")
    if isinstance(assembly, dict):
        metadata["result_assembly"] = assembly
    if document.graph is not None:
        metadata[PROVENANCE_KEY] = document.graph
    result = ArrayProcessingResult(
        _display_name(path, document),
        data,
        list(backing.axis_labels or []),
        axis_scales=(list(backing.axis_scales) if backing.axis_scales else None),
        scale_unit=str(backing.scale_unit or "px"),
        metadata=metadata,
    )

    # Generic identity fields are written beside every image result. Restore
    # them when available so reopening does not pretend this is a brand-new
    # reconstruction object.
    try:
        attrs = backing.attrs or {}
        for attr in ("result_uid", "dataset_uid", "coordinate_space_uid"):
            value = attrs.get(attr)
            if value:
                setattr(result, attr, str(value))
        lineage = attrs.get("lineage")
        if isinstance(lineage, str):
            import json
            try:
                lineage = json.loads(lineage)
            except ValueError:
                lineage = None
        if isinstance(lineage, (list, tuple)):
            result.lineage = tuple(str(item) for item in lineage)
    except Exception:
        pass
    from imswitch.improcess.model.result_placement import restore_saved_placement

    restore_saved_placement(result, getattr(backing, "attrs", None) or {})

    curve = _as_curve(result, backing)
    if curve is not result:
        for attr in ("result_uid", "dataset_uid", "coordinate_space_uid", "lineage"):
            setattr(curve, attr, getattr(result, attr))
        backing.checkAndUnloadData()
        return _mark_restored(curve, path, session_origin)
    result._session_backing_data_obj = backing
    return _mark_restored(result, path, session_origin)


def load_saved_non_image_result(path: str | Path):
    """A saved points, table, curve, value, event or tracks result as the
    type that wrote it; ``None`` when ``path`` is an image, a recording or
    anything else (the ordinary loader then takes it).

    For the ordinary open path (File > Open, Quick load, a dropped file):
    without this, only a Session brought such a file back as what it was; the
    ordinary loader showed a points file as a picture of its coordinate table
    and had no image to show for a curve. Raises ``ValueError`` when the file
    says it is such a result and cannot be read.
    """
    from imswitch.improcess.model.result_io import format_for_path

    path = Path(path).expanduser().resolve()
    if format_for_path(path, default="") not in ("hdf5", "zarr"):
        return None
    try:
        document = read_provenance(path)
    except Exception:
        return None
    restored = _load_non_image_result(path, document)
    if restored is not None:
        return _mark_restored(restored, path, None)
    if _root_kind(path) != "curve":
        return None
    # A curve is written by the image writer (see _as_curve).
    restored = load_saved_result(path)
    if getattr(restored, "kind", None) == "curve":
        return restored
    backing = getattr(restored, "_session_backing_data_obj", None)
    if backing is not None:
        backing.checkAndUnloadData()
    return None


def _root_kind(path: Path):
    """The ``kind`` a saved result's container names at its root, or None."""
    from imswitch.improcess.model.container_io import open_container
    from imswitch.improcess.model.result_io import format_for_path

    try:
        with open_container(path, format_for_path(path, default=""), "r") as container:
            return _decode_annotation(container.attr("kind"))
    except Exception:
        return None


def _mark_restored(result, path: Path, session_origin: str | None):
    result._session_saved_path = str(path)
    result._session_restored = True
    if session_origin:
        # Lifecycle/debug metadata only. Active-Session association is always
        # resolved from provenance, never from this origin marker.
        result._session_origin = str(session_origin)
    return result


__all__ = [
    "load_saved_non_image_result", "load_saved_result", "read_saved_result_metadata",
]
