"""Add attributes to recordings that are already finalized.

A time lapse is written one item (file or group) per timepoint, each closed
when its timepoint ends. That the lapse as a whole stopped early is known only
after its last item was closed -- or, stopped between timepoints, when no item
is open at all -- so the lapse-level outcome
(``imswitch.imcommon.model.acquisition_metadata``: ``LAPSE_OUTCOME_KEY`` and
its counts) is added to the finished items afterwards, wherever each format
keeps the item's own ``recording:completion_outcome``:

* HDF5 / Zarr: the attributes of the node that carries the item's outcome
  (its ``data`` array, or the item group itself);
* OME-TIFF: the ImSwitch ``MapAnnotation`` of the file's OME-XML, rewritten in
  place with ``tifffile.tiffcomment``.

Only attributes are written; no pixel is touched.
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from typing import Any, Mapping

from imswitch.imcommon.model.ome_metadata import ANNOTATION_NAMESPACE

_OUTCOME = "recording:completion_outcome"


def annotate_recorded_item(path: str, group: str | None, attrs: Mapping[str, Any]) -> int:
    """Add ``attrs`` to one finished recording item. Returns how many nodes
    (or TIFF images) were annotated; raises when the item cannot be."""
    lowered = str(path).lower()
    if lowered.endswith((".tif", ".tiff")):
        return _annotate_tiff(path, attrs)
    if lowered.endswith(".zarr") or os.path.isdir(path):
        import zarr
        root = zarr.open(str(path), mode="r+")
        return _annotate_tree(root, group, attrs)
    import h5py
    with h5py.File(str(path), "r+") as root:
        return _annotate_tree(root, group, attrs)


def _annotate_tree(root, group, attrs) -> int:
    node = root[group] if group else root
    targets = []
    if _OUTCOME in node.attrs:
        targets.append(node)
    for name in ("data",) + tuple(_child_names(node)):
        try:
            child = node[name]
        except Exception:
            continue
        if child not in targets and _OUTCOME in getattr(child, "attrs", {}):
            targets.append(child)
    if not targets:
        targets = [node]
    for target in targets:
        for key, value in attrs.items():
            target.attrs[key] = value
    return len(targets)


def _child_names(node):
    keys = getattr(node, "keys", None)
    if not callable(keys):
        return ()
    try:
        return tuple(keys())
    except Exception:
        return ()


def _annotate_tiff(path, attrs) -> int:
    import tifffile

    xml = tifffile.tiffcomment(str(path))
    if isinstance(xml, bytes):
        xml = xml.decode("utf-8", "replace")
    if not xml or "<OME" not in xml:
        raise ValueError(f"{path} carries no OME-XML to annotate")
    namespace = xml.split('xmlns="', 1)[1].split('"', 1)[0] if 'xmlns="' in xml else ""
    if namespace:
        ET.register_namespace("", namespace)
    root = ET.fromstring(xml)
    ns = f"{{{namespace}}}" if namespace else ""
    annotation = None
    for candidate in root.iter(f"{ns}MapAnnotation"):
        if candidate.get("Namespace") == ANNOTATION_NAMESPACE:
            annotation = candidate
            break
    images = root.findall(f"{ns}Image")
    if annotation is None:
        # No ImSwitch annotation yet: add one and reference it from every image.
        annotations = root.find(f"{ns}StructuredAnnotations")
        if annotations is None:
            annotations = ET.SubElement(root, f"{ns}StructuredAnnotations")
        identifier = f"Annotation:imswitch-lapse-{len(list(annotations))}"
        annotation = ET.SubElement(annotations, f"{ns}MapAnnotation",
                                   {"ID": identifier, "Namespace": ANNOTATION_NAMESPACE})
        for image in images:
            ET.SubElement(image, f"{ns}AnnotationRef", {"ID": identifier})
    value = annotation.find(f"{ns}Value")
    if value is None:
        value = ET.SubElement(annotation, f"{ns}Value")
    existing = {item.get("K"): item for item in value.findall(f"{ns}M")}
    for key, item_value in attrs.items():
        item = existing.get(key)
        if item is None:
            item = ET.SubElement(value, f"{ns}M", {"K": key})
        item.text = str(item_value)
    text = ET.tostring(root, encoding="unicode")
    stripped = xml.lstrip()
    if stripped.startswith("<?xml"):
        # Readers (tifffile's is_ome among them) look for the declaration.
        text = stripped[: stripped.index("?>") + 2] + text
    text = text.encode("ascii", "xmlcharrefreplace").decode("ascii")
    tifffile.tiffcomment(str(path), comment=text)
    return max(1, len(images))


__all__ = ["annotate_recorded_item"]
